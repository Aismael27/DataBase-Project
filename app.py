import math
import os
from datetime import datetime, timezone
from bson import ObjectId
from bson.decimal128 import Decimal128
from flask import Flask, jsonify, request, send_from_directory
from flask.json.provider import DefaultJSONProvider
from werkzeug.exceptions import HTTPException

import queries


# setup

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


class MongoJSON(DefaultJSONProvider): # teaches flask how to write mongo's own types into json
    sort_keys = False # keep field order, the UI uses it to lay out its forms

    @staticmethod
    def default(value):
        if isinstance(value, ObjectId):
            return str(value)
        if isinstance(value, Decimal128):
            return float(value.to_decimal())
        if isinstance(value, datetime):
            return value.isoformat() + "Z"
        return DefaultJSONProvider.default(value)


app = Flask(__name__)
app.json = MongoJSON(app)


# schema

# Every entity the UI can register, search and edit.
# 'name' is the field shown to the user, 'f' holds the editable fields and their types.
# Field types: 's' = text, 'n' = number, 'r:<collection>' = reference to another document (ObjectId).
# index.html reads these keys straight off /api/schema, so the key names have to stay as they are.
ENTITIES = {
    "players": {
        "name": "player_name",
        "f": {"player_name": "s", "jersey_number": "n", "primary_position": "s", "team_id": "r:teams"},
    },
    "teams": {
        "name": "team_name",
        "f": {"team_name": "s", "country": "s", "league_id": "r:leagues", "coach_id": "r:coaches"},
    },
    "coaches": {
        "name": "coach_name",
        "f": {"coach_name": "s"},
    },
    "leagues": {
        "name": "league_name",
        "f": {"league_name": "s"},
    },
    "championships": {
        "name": "championship_name",
        "f": {"championship_name": "s", "season": "s", "league_id": "r:leagues"},
    },
}
PICKER_EXTRA = {"players": "team", "teams": "country", "championships": "season"} # shown next to the name in the pickers
STAT_FIELDS = ["goals", "assists", "passes_completed", "saves", "fouls", "tackles", "dribbles"]

RATING_WEIGHTS = {
    "goals": 5.0,
    "assists": 3.0,
    "saves": 2.0,
    "tackles": 1.0,
    "dribbles": 0.5,
    "passes_completed": 0.02, # fifty completed passes are worth one point
    "fouls": -1.0,
}
LEADERBOARD_KINDS = ("players", "teams")
UPDATABLE = ("players", "teams", "coaches")
DELETABLE = ("players", "coaches")


# errors

class ApiError(Exception): # an error carrying an http status code, so the UI can show the message
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


@app.errorhandler(Exception)
def on_error(error): # every error leaves as json, so the UI always has something to show
    if isinstance(error, ApiError):
        return jsonify(error=str(error)), error.status
    if isinstance(error, HTTPException):
        return jsonify(error=error.description), error.code
    return jsonify(error=str(error)), 500


# checking what was submitted

def get_entity(collectionName): # returns the schema entry for one collection, or raises a 404
    if collectionName not in ENTITIES:
        raise ApiError(404, "Unknown collection")
    return ENTITIES[collectionName]


def text_fields(entity): # the field names worth matching a keyword against
    toReturn = []
    for fieldName, fieldType in entity["f"].items():
        if fieldType == "s":
            toReturn.append(fieldName)
    return toReturn


def to_object_id(value): # turns a 24 character id string from the UI into a mongo ObjectId
    try:
        return ObjectId(str(value))
    except Exception:
        raise ApiError(400, "Choose a record first")


def clean_value(fieldName, fieldType, value): # validates one submitted field and returns it ready to store, or None if it was left blank
    if value is None or str(value).strip() == "":
        if fieldType == "s": # text fields are never allowed to be blank
            raise ApiError(400, f"{fieldName} is required")
        return None
    if fieldType == "n":
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = math.nan
        if not math.isfinite(number):
            raise ApiError(400, f"{fieldName} must be a number")
        if number.is_integer(): # store 3 rather than 3.0
            return int(number)
        return number
    if fieldType.startswith("r:"): # a reference, so check the document it points at really exists
        referencedCollection = fieldType[2:]
        objectId = to_object_id(value)
        if not queries.record_exists(referencedCollection, objectId):
            raise ApiError(400, f"{fieldName}: record not found in {referencedCollection}")
        return objectId
    return str(value).strip()


def require_value(fieldName, fieldType, value): # same as clean_value, but a blank is an error instead of None
    cleaned = clean_value(fieldName, fieldType, value)
    if cleaned is None:
        raise ApiError(400, f"{fieldName} is required")
    return cleaned


def to_number(value): # turns one stat box from the UI into a number, counting anything unusable as 0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    if not math.isfinite(number):
        return 0
    if number.is_integer():
        return int(number)
    return number


# turning documents into what the UI wants

def serialize_doc(doc): # swaps mongo's _id for a plain string 'id' the UI can put in a form
    toReturn = {"id": str(doc["_id"])}
    for key, value in doc.items():
        if key != "_id":
            toReturn[key] = value
    return toReturn


def add_names_and_labels(collectionName, docs): # replaces reference ids (team_id, coach_id...) with readable names and adds a picker label
    entity = get_entity(collectionName)

    references = {} # field name -> the collection it points at
    for fieldName, fieldType in entity["f"].items():
        if fieldType.startswith("r:"):
            references[fieldName] = fieldType[2:]

    namesById = {} # field name -> {id of the referenced document: its name}
    for fieldName, referencedCollection in references.items():
        wantedIds = set()
        for doc in docs:
            if doc.get(fieldName):
                wantedIds.add(doc[fieldName])
        nameField = ENTITIES[referencedCollection]["name"]
        namesById[fieldName] = queries.names_by_id(referencedCollection, nameField, wantedIds)

    toReturn = []
    for doc in docs:
        row = serialize_doc(doc)
        for fieldName in references:
            referencedId = row.pop(fieldName, None)
            row[fieldName[:-3]] = namesById[fieldName].get(referencedId) # team_id becomes team
        extra = row.get(PICKER_EXTRA.get(collectionName, "")) # the team, country or season, if the entity has one
        if extra:
            row["label"] = f"{row.get(entity['name'])} ({extra})"
        else:
            row["label"] = str(row.get(entity["name"]))
        toReturn.append(row)
    return toReturn


def describe_game(game): # adds the team names, the winner and a picker label to one game document
    homeId = game.get("home_team_id")
    awayId = game.get("away_team_id")
    wantedIds = []
    for teamId in (homeId, awayId):
        if teamId:
            wantedIds.append(teamId)
    teamNames = queries.names_by_id("teams", "team_name", wantedIds)
    home = teamNames.get(homeId, "Unknown team")
    away = teamNames.get(awayId, "Unknown team")

    homeScore = game.get("home_score")
    awayScore = game.get("away_score")
    if homeScore is None or awayScore is None:
        winner = "Not recorded"
    elif homeScore > awayScore:
        winner = home
    elif homeScore < awayScore:
        winner = away
    else:
        winner = "Draw"
    if winner == "Draw": # a drawn knockout game can still have been settled on penalties
        shootoutHome = game.get("shootout_home_goals")
        shootoutAway = game.get("shootout_away_goals")
        if shootoutHome is not None and shootoutAway is not None and shootoutHome != shootoutAway:
            if shootoutHome > shootoutAway:
                winner = f"{home} (penalties)"
            else:
                winner = f"{away} (penalties)"

    if isinstance(game.get("date"), datetime):
        day = game["date"].strftime("%Y-%m-%d")
    else:
        day = ""

    toReturn = serialize_doc(game)
    toReturn["home_name"] = home
    toReturn["away_name"] = away
    toReturn["winner"] = winner
    toReturn["label"] = f"{home} {homeScore}-{awayScore} {away} ({day})"
    return toReturn


# routes

@app.get("/")
def index(): # serves the single page UI
    return send_from_directory(BASE_DIR, "index.html")


@app.get("/api/schema")
def schema(): # tells the UI which entities, fields and stats exist, so it can build its own forms
    return jsonify(entities=ENTITIES, stats=STAT_FIELDS)


@app.get("/api/roster/<teamId>")
def roster(teamId): # returns the players on one team, used to build the stats table on the play game screen
    toReturn = []
    for player in queries.players_on_team(to_object_id(teamId)):
        toReturn.append({"id": str(player["_id"]), "player_name": player.get("player_name")})
    return jsonify(toReturn)


@app.post("/api/register/<collectionName>")
def register(collectionName): # registers one new player / team / coach / league / championship
    entity = get_entity(collectionName)
    body = request.get_json(silent=True) or {}
    doc = {}
    for fieldName, fieldType in entity["f"].items():
        doc[fieldName] = clean_value(fieldName, fieldType, body.get(fieldName))
    doc["source"] = "app" # so rows added here can be told apart from the imported ones
    return jsonify(id=str(queries.insert(collectionName, doc)))


@app.post("/api/games/play")
def play(): # saves one game, then a stats row for every player on both teams
    body = request.get_json(silent=True) or {}
    homeId = require_value("home_team_id", "r:teams", body.get("home_team_id"))
    awayId = require_value("away_team_id", "r:teams", body.get("away_team_id"))
    if homeId == awayId:
        raise ApiError(400, "Pick two different teams")

    championshipId = clean_value("championship_id", "r:championships", body.get("championship_id"))
    championship = None
    if championshipId:
        championship = queries.find_by_id("championships", championshipId)

    try:
        if body.get("date"):
            kickoff = datetime.fromisoformat(str(body["date"]).replace("Z", "+00:00"))
        else:
            kickoff = datetime.now(timezone.utc)
        kickoff = kickoff.astimezone(timezone.utc).replace(tzinfo=None) # the rest of the data is naive utc
    except ValueError:
        raise ApiError(400, "Invalid kick-off time")

    game = {
        "source": "app",
        "date": kickoff,
        "home_team_id": homeId,
        "away_team_id": awayId,
        "home_score": require_value("home_score", "n", body.get("home_score")),
        "away_score": require_value("away_score", "n", body.get("away_score")),
        "duration": require_value("duration", "n", body.get("duration")),
        "home_possession": float(require_value("home_possession", "n", body.get("home_possession"))),
        "championship_id": championshipId,
        "season": None,
        "competition_name": None,
    }
    if championship: # copied onto the game so searching by season or competition stays one query
        game["season"] = championship.get("season")
        game["competition_name"] = championship.get("championship_name")

    givenStats = {} # player id -> the stats row the UI sent for that player
    for row in (body.get("stats") or []):
        givenStats[str(row.get("player_id"))] = row

    players = queries.players_on_teams([homeId, awayId])
    game["_id"] = queries.insert("games", game) # the stats rows point back at this id

    stats = []
    for player in players:
        given = givenStats.get(str(player["_id"]), {})
        statRow = {
            "source": "app",
            "game_id": game["_id"],
            "player_id": player["_id"],
            "team_id": player["team_id"],
            "position": player.get("primary_position"),
            "jersey_number": player.get("jersey_number"),
        }
        for statName in STAT_FIELDS:
            statRow[statName] = to_number(given.get(statName)) # a box left empty counts as 0
        stats.append(statRow)

    try:
        if stats:
            queries.insert_stats(stats)
    except Exception:
        queries.delete_game(game["_id"]) # don't leave a game behind with no stats
        raise

    toReturn = describe_game(game)
    toReturn["stats_saved"] = len(stats)
    return jsonify(toReturn)


@app.post("/api/transfer")
def transfer(): # moves one player to a different team and returns a message for the UI
    body = request.get_json(silent=True) or {}
    playerId = require_value("player_id", "r:players", body.get("player_id"))
    teamId = require_value("team_id", "r:teams", body.get("team_id"))
    player = queries.find_by_id("players", playerId)
    team = queries.find_by_id("teams", teamId)
    if player.get("team_id") == teamId:
        raise ApiError(400, f"{player.get('player_name')} already plays for {team.get('team_name')}")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    queries.move_player_to_team(playerId, teamId, today)
    return jsonify(message=f"{player.get('player_name')} moved to {team.get('team_name')}")


@app.get("/api/search/<collectionName>")
def search(collectionName): # searches one collection by keyword and returns rows ready for the results table
    keyword = request.args.get("q", "").strip()
    limit = min(int(request.args.get("limit") or 100), 100)

    if collectionName == "games":
        toReturn = []
        for game in queries.search_games(keyword, limit):
            toReturn.append(describe_game(game))
        return jsonify(toReturn)

    entity = get_entity(collectionName)
    docs = queries.search(collectionName, text_fields(entity), entity["name"], keyword, limit)
    return jsonify(add_names_and_labels(collectionName, docs))


@app.get("/api/winner/<gameId>")
def winner(gameId): # looks up one game and reports who won it
    game = queries.find_by_id("games", to_object_id(gameId))
    if not game:
        raise ApiError(404, "Game not found")
    return jsonify(describe_game(game))


@app.get("/api/stats/<playerId>")
def player_stats(playerId): # one player's career totals, and their line in every game they played
    objectId = to_object_id(playerId)
    player = queries.find_by_id("players", objectId)
    if not player:
        raise ApiError(404, "Player not found")

    lines = queries.player_stat_lines(objectId)
    totals = queries.player_career_totals(objectId, STAT_FIELDS)

    wantedIds = set() # every team named on this screen, looked up in one query
    if player.get("team_id"):
        wantedIds.add(player["team_id"])
    for line in lines:
        for key in ("home_team_id", "away_team_id"):
            if line["game"].get(key):
                wantedIds.add(line["game"][key])
    teamNames = queries.names_by_id("teams", "team_name", wantedIds)

    games = []
    for line in lines:
        game = line["game"]
        home = teamNames.get(game.get("home_team_id"), "Unknown team")
        away = teamNames.get(game.get("away_team_id"), "Unknown team")
        if line.get("team_id") == game.get("away_team_id"): # the opponent is whichever side they were not on
            opponent = home
        else:
            opponent = away
        row = {
            "date": game.get("date"),
            "opponent": opponent,
            "score": f"{game.get('home_score')}-{game.get('away_score')}",
            "competition": game.get("competition_name"),
        }
        for statName in STAT_FIELDS:
            row[statName] = line.get(statName, 0)
        games.append(row)

    careerTotals = {"games_played": 0} # zeros rather than a blank table for a player who has not played
    for statName in STAT_FIELDS:
        careerTotals[statName] = 0
    if totals:
        careerTotals["games_played"] = totals.get("games_played", 0)
        for statName in STAT_FIELDS:
            careerTotals[statName] = totals.get(statName, 0)

    return jsonify(
        player={
            "id": str(player["_id"]),
            "player_name": player.get("player_name"),
            "team": teamNames.get(player.get("team_id")),
            "primary_position": player.get("primary_position"),
            "jersey_number": player.get("jersey_number"),
        },
        totals=careerTotals,
        games=games,
    )


@app.get("/api/leaderboard/<kind>")
def leaderboard(kind): # ranks players, or whole teams, by the weighted rating
    if kind not in LEADERBOARD_KINDS:
        raise ApiError(404, "Leaderboard must be players or teams")
    limit = min(int(request.args.get("limit") or 25), 100)

    leagueId = request.args.get("league_id") or ""
    teamIds = None # None means every league
    league = None
    if leagueId:
        league = queries.find_by_id("leagues", to_object_id(leagueId))
        if not league:
            raise ApiError(404, "League not found")
        teamIds = queries.team_ids_in_league(league["_id"])

    if kind == "players":
        found = queries.player_leaderboard(RATING_WEIGHTS, STAT_FIELDS, teamIds, limit)
    else:
        found = queries.team_leaderboard(RATING_WEIGHTS, STAT_FIELDS, teamIds, limit)

    wantedIds = set() # the team each ranked player belongs to, named in one query
    for entry in found:
        if kind == "players" and entry["player"].get("team_id"):
            wantedIds.add(entry["player"]["team_id"])
    teamNames = queries.names_by_id("teams", "team_name", wantedIds)

    rows = []
    for position, entry in enumerate(found, start=1):
        if kind == "players":
            name = entry["player"].get("player_name")
            belongsTo = teamNames.get(entry["player"].get("team_id"))
        else:
            name = entry["team"].get("team_name")
            belongsTo = entry["team"].get("country")
        row = {
            "rank": position,
            "name": name,
            "belongs_to": belongsTo,
            "games_played": entry.get("games_played", 0),
            "rating": round(entry.get("rating", 0), 2),
            "rating_per_game": round(entry.get("rating_per_game", 0), 2),
        }
        if kind == "teams":
            row["players_used"] = entry.get("players_used", 0)
        for statName in STAT_FIELDS:
            row[statName] = entry.get(statName, 0)
        rows.append(row)

    return jsonify(
        kind=kind,
        league=league.get("league_name") if league else None,
        weights=RATING_WEIGHTS,
        rows=rows,
    )


@app.patch("/api/<collectionName>/<recordId>")
def update(collectionName, recordId): # changes one attribute of a player / team / coach
    entity = get_entity(collectionName)
    if collectionName not in UPDATABLE:
        raise ApiError(400, f"Cannot update {collectionName}")
    body = request.get_json(silent=True) or {}
    fieldName = body.get("field")
    fieldType = entity["f"].get(fieldName)
    if not fieldType:
        raise ApiError(400, "Unknown attribute")
    value = clean_value(fieldName, fieldType, body.get("value"))
    if not queries.update_field(collectionName, to_object_id(recordId), fieldName, value):
        raise ApiError(404, "Record not found")
    return jsonify(message=f"Updated {fieldName}")


@app.delete("/api/<collectionName>/<recordId>")
def delete(collectionName, recordId): # deletes one player or coach and tidies up what pointed at them
    get_entity(collectionName)
    if collectionName not in DELETABLE:
        raise ApiError(400, f"Cannot delete {collectionName}")
    recordObjectId = to_object_id(recordId)
    if not queries.delete_by_id(collectionName, recordObjectId):
        raise ApiError(404, "Record not found")
    if collectionName == "players":
        queries.delete_stats_for_player(recordObjectId)
    else:
        queries.remove_coach_from_teams(recordObjectId)
    return jsonify(message=f"Deleted {collectionName[:-1]}")


# startup

def detect_coach_field(): # the coaches collection wasn't shared, so work its name field out from a sample document
    sample = queries.sample_document("coaches")
    if not sample or "coach_name" in sample:
        return
    for fieldName, value in sample.items():
        if "name" in fieldName and isinstance(value, str):
            ENTITIES["coaches"].update(name=fieldName, f={fieldName: "s"})
            return


if __name__ == "__main__":
    if not os.path.exists(os.path.join(BASE_DIR, "index.html")):
        raise SystemExit(f"index.html not found. Put it in the same folder as app.py ({BASE_DIR}).")
    try:
        queries.ping()
        collectionNames = queries.collection_names()
        detect_coach_field()
    except Exception as e:
        raise SystemExit(f"Could not connect to MongoDB Atlas: {e}\n"
                         "Check MONGO_URI, the database user's password, and that your current "
                         "IP address is in the cluster's Network Access list.")
    print(f"Connected to MongoDB Atlas. Database '{queries.DB_NAME}' has collections: {sorted(collectionNames) or 'none'}")
    missing = []
    for name in list(ENTITIES) + ["games", "stats"]:
        if name not in collectionNames:
            missing.append(name)
    if missing:
        print(f"WARNING: these collections were not found: {missing}. Check that DB_NAME ('{queries.DB_NAME}') is correct.")
    port = int(os.environ.get("PORT", 3000)) # queries.py loaded .env when it was imported
    print(f"Open http://localhost:{port}")
    app.run(port=port)

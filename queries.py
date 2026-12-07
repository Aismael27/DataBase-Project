import os
import re
from bson import ObjectId
from dotenv import load_dotenv
from pymongo import MongoClient


# connecting - mostly boilerplate code found online and claude

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

MONGO_URI = os.environ.get("MONGO_URI")
if not MONGO_URI:
    raise SystemExit("MONGO_URI is not set. Copy .env.template to .env and put your MongoDB Atlas connection string in it.")
DB_NAME = os.environ.get("DB_NAME", "soccer")

try: # a mongodb+srv:// address is looked up here and now, so a typo in it fails at startup
    client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=5000)
except Exception as e:
    raise SystemExit(f"MONGO_URI could not be used: {e}\nCheck the connection string in .env.")
db = client[DB_NAME]

### Some claude helper functions:

def collection(name): # shorthand for one collection, so the queries below read cleanly
    return db[name]


def ping(): # raises if the cluster cannot be reached, used once at startup
    client.admin.command("ping")


def collection_names(): # the collections that actually exist, used to warn about a wrong DB_NAME
    return db.list_collection_names()


def sample_document(collectionName): # any one document, for inspecting a collection we did not create
    return collection(collectionName).find_one({}, {"_id": 0})

### end helpers

# get records

### Some claude helper functions:

def find_by_id(collectionName, recordId): # the whole document with this _id, or None
    return collection(collectionName).find_one({"_id": recordId})


def record_exists(collectionName, recordId): # True if that _id is there, asking for nothing but the key
    found = collection(collectionName).find_one({"_id": recordId}, {"_id": 1})
    return found is not None

### End claude helper functions

def names_by_id(collectionName, nameField, ids): # get a name from an id
    found = collection(collectionName).find({"_id": {"$in": list(ids)}}, {nameField: 1})
    toReturn = {}
    for doc in found:
        toReturn[doc["_id"]] = doc.get(nameField)
    return toReturn


# searching

### Some claude helper functions:

def id_conditions(keyword): # pasting a 24 character record id into the search box finds that record
    if re.fullmatch(r"[0-9a-fA-F]{24}", keyword):
        return [{"_id": ObjectId(keyword)}]
    return []


def keyword_conditions(textFields, keyword):
    """
    Builds one "this field contains the keyword" filter per text field.

    The keyword is escaped first
    """
    pattern = re.compile(re.escape(keyword), re.IGNORECASE)
    conditions = []
    for fieldName in textFields:
        conditions.append({fieldName: pattern})
    return conditions + id_conditions(keyword)



def match_any(conditions, keyword): # an empty search box lists everything
    if not keyword:
        return {}
    return {"$or": conditions}


def search(collectionName, textFields, sortField, keyword, limit):
    """Keyword search over one collection, in alphabetical order by its name field."""
    query = match_any(keyword_conditions(textFields, keyword), keyword)
    found = collection(collectionName).find(query)
    return list(found.sort(sortField, 1).limit(limit))

### End helper functions

def search_games(keyword, limit):
    pattern = re.compile(re.escape(keyword), re.IGNORECASE)
    teamIds = []
    for team in collection("teams").find({"team_name": pattern}, {"_id": 1}).limit(500): # find which teams match the keyword and then look for games played by any of them
        teamIds.append(team["_id"])

    conditions = [
        {"home_team_id": {"$in": teamIds}},
        {"away_team_id": {"$in": teamIds}},
        {"competition_name": pattern},
        {"season": pattern},
        {"stage": pattern},
    ] + id_conditions(keyword)

    found = collection("games").find(match_any(conditions, keyword))
    return list(found.sort("date", -1).limit(limit))


def players_on_team(teamId, limit=80): # one team in name order
    found = collection("players").find({"team_id": teamId}, {"player_name": 1})
    return list(found.sort("player_name", 1).limit(limit))


def players_on_teams(teamIds): # everyone in a game
    return list(collection("players").find({"team_id": {"$in": teamIds}}))


# player stats



def player_career_totals(playerId, statFields): # adds every stat up across all the games the player played
    totals = {"_id": None, "games_played": {"$sum": 1}}
    for statName in statFields:
        totals[statName] = {"$sum": f"${statName}"}
    pipeline = [
        {"$match": {"player_id": playerId}}, # only this player's rows
        {"$group": totals},                  # collapse them into one document, adding as it goes
    ]
    found = list(collection("stats").aggregate(pipeline))
    if not found: # the player has never played
        return None
    return found[0]


def player_stat_lines(playerId, limit=50): # one row per game, with the game itself joined on
    pipeline = [
        {"$match": {"player_id": playerId}},
        {"$lookup": { # $lookup is mongo's join: fetch the games document this stats row points at
            "from": "games",
            "localField": "game_id",
            "foreignField": "_id",
            "as": "game",
        }},
        {"$unwind": "$game"},         # $lookup hands back a list, and there is only ever one game
        {"$sort": {"game.date": -1}}, # newest first
        {"$limit": limit},
    ]
    return list(collection("stats").aggregate(pipeline))




# leaderboard

### Some claude helper functions:

def team_ids_in_league(leagueId): # the teams that make up one league, used to narrow a leaderboard
    found = collection("teams").find({"league_id": leagueId}, {"_id": 1})
    toReturn = []
    for team in found:
        toReturn.append(team["_id"])
    return toReturn


def rating_expression(weights): # builds "goals*5 + assists*3 + ..." as something mongo can work out
    terms = []
    for statName, weight in weights.items():
        terms.append({"$multiply": [f"${statName}", weight]})
    return {"$add": terms}


def sum_every_stat(statFields, groupBy): # the $group stage both leaderboards share
    totals = {"_id": groupBy}
    for statName in statFields:
        totals[statName] = {"$sum": f"${statName}"}
    return totals


def player_leaderboard(weights, statFields, teamIds, limit):
    
    #Ranks players by a score worked out from their stats.
    totals = sum_every_stat(statFields, "$player_id")
    totals["games_played"] = {"$sum": 1} # one stats row per player per game

    pipeline = []
    if teamIds is not None: # limited to one league
        pipeline.append({"$match": {"team_id": {"$in": teamIds}}})
    pipeline += [
        {"$group": totals},
        {"$addFields": {"rating": rating_expression(weights)}},
        {"$addFields": {"rating_per_game": {"$divide": ["$rating", "$games_played"]}}},
        {"$sort": {"rating": -1}},
        {"$limit": limit},
        {"$lookup": {"from": "players", "localField": "_id", "foreignField": "_id", "as": "player"}},
        {"$unwind": "$player"},
    ]
    return list(collection("stats").aggregate(pipeline))


def team_leaderboard(weights, statFields, teamIds, limit):
    
    totals = sum_every_stat(statFields, "$team_id")
    totals["games"] = {"$addToSet": "$game_id"}
    totals["squad"] = {"$addToSet": "$player_id"}

    pipeline = []
    if teamIds is not None:
        pipeline.append({"$match": {"team_id": {"$in": teamIds}}})
    pipeline += [
        {"$group": totals},
        {"$addFields": {"games_played": {"$size": "$games"}, "players_used": {"$size": "$squad"}}},
        {"$addFields": {"rating": rating_expression(weights)}},
        {"$addFields": {"rating_per_game": {"$divide": ["$rating", "$games_played"]}}},
        {"$sort": {"rating": -1}},
        {"$limit": limit},
        {"$lookup": {"from": "teams", "localField": "_id", "foreignField": "_id", "as": "team"}},
        {"$unwind": "$team"},
        {"$project": {"games": 0, "squad": 0}}, # the id lists were only needed for the counts
    ]
    return list(collection("stats").aggregate(pipeline))

### End claude helper functions


# writing records

def insert(collectionName, doc): # adds one document
    return collection(collectionName).insert_one(doc).inserted_id


def insert_stats(rows): # one stats document per player
    collection("stats").insert_many(rows)


def update_field(collectionName, recordId, fieldName, value):
    changed = collection(collectionName).update_one({"_id": recordId}, {"$set": {fieldName: value}})
    return changed.matched_count > 0


def move_player_to_team(playerId, teamId, today): # transfering to a new team with timestamp
    collection("players").update_one(
        {"_id": playerId},
        {"$set": {"team_id": teamId, "team_as_of": today}},
    )


def delete_by_id(collectionName, recordId): # returns False if there was nothing there to delete
    deleted = collection(collectionName).delete_one({"_id": recordId})
    return deleted.deleted_count > 0


def delete_stats_for_player(playerId): # delete player's stats when the player is deleted.
    collection("stats").delete_many({"player_id": playerId})


def remove_coach_from_teams(coachId): # teams keep running with no coach, so the field is just cleared
    collection("teams").update_many({"coach_id": coachId}, {"$set": {"coach_id": None}})


def delete_game(gameId): # undoes a game whose stats could not be saved
    collection("games").delete_one({"_id": gameId})

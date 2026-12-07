# Soccer Tracker Database Project

## Requirements

- Python 3.9+
- flask>=2.2
- pymongo[srv]>=4.6
- python-dotenv>=1.0
- A MongoDB Atlas database

## Setup

1. Create and activate a virtual environment:

```bash
python -m venv .venv && source .venv/bin/activate
```

2. Install the dependencies:

```bash
pip install -r requirements.txt
```

3. Link the database on MongoDB Atlas (https://cloud.mongodb.com):
   - Under **Network Access**, add your current IP address to the access list.
   - On the cluster, choose **Connect → Drivers** and copy the connection
     string. Replace <user> and <password> with username and password.

4. Copy `.env.template` to `.env`:

```bash
cp .env.template .env
```

5. Open `.env` and fill in the values:

```bash
MONGO_URI="<connection string>"
DB_NAME="soccer_stat_tracker_history"
PORT=3000
```

   The app loads this file on startup, so there is nothing to export by hand.
   `.env` is gitignored, so the password stays on your own machine.

6. Start the app:

```bash
python app.py
```

7. Open http://localhost:3000 in a browser.

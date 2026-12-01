# Nutrition Fact Checker Agent

CSE 412 final project. A command line application that answers plain English
questions about packaged foods by querying a PostgreSQL database with an LLM
agent. The database reconciles nutrition data from two sources, **USDA
FoodData Central** (Branded Foods) and **Open Food Facts**, matched by barcode,
and flags where the two sources disagree.

You ask a question in English. Google's Gemini model plans the work, reads the
schema, writes a single read only SQL query, verifies it, and formats the
answer. The agent can only read the database.

## What you need

- **Python 3.10+**
- **PostgreSQL 13+**
- **A free Gemini API key** from https://aistudio.google.com/apikey

## Setup

**1. Install the two Python packages:**

```
pip install google-genai psycopg2-binary
```

**2. Create the database and load the provided dump.** `nutrition.dump` in this
repo is a compressed custom format dump containing the full schema, data, and
indexes, so there is nothing to build:

```
createdb nutrition
pg_restore --no-owner --no-privileges --dbname nutrition nutrition.dump
```

**3. Provide your Gemini API key.** Either set it in your environment:

```
export GEMINI_API_KEY="your-key-here"
```

or just launch the program and paste it when prompted.

## Run it

```
python ff_checker.py
```

At launch it asks for the PostgreSQL connection settings (press Enter to accept
each default: database `nutrition`, your username, `localhost`, port `5432`),
then prints a help screen and keeps taking questions until you exit.

At the prompt you can:

- **Type a question** in plain English about products, nutrients, or source discrepancies
- **Type a number 1-5** to run one of the built-in sample questions
- **`samples`** to list the sample questions again
- **`help`** to reprint the help screen
- **`exit`** or **`quit`** to leave

Add the `-d` flag (`python ff_checker.py -d`) to see the agent's tool calls and
the SQL it runs.

## Sample questions

1. Find products where USDA and Open Food Facts disagree on sodium by more than 20%
2. Which brands have the most nutrition data conflicts between the two sources?
3. Show breakfast products under 5g of sugar per 100g that both sources agree on
4. Look up a product and show its sugar per serving from each source
5. For a product reported by both sources, which source is more complete, and why?

## Notes for reviewers

- If a key hits a rate limit, the program can rotate across several keys when you
  set `GEMINI_API_KEYS` to a comma-separated list; a single `GEMINI_API_KEY` is
  all that is required.

## Authors

Alex Searle, Bracken Peterson, Hung Lu

'''
▄▀▀▀▄ ▄▀▀▀▄ ▀█▀▀█        ▄█  ▄█  ▄▀▀▀▄
█     ▀▄▄▄   █▄▄       ▄▀ █   █    ▄▄▀
█   ▄ ▄   █  █  ▄      ▀▀▀█▀  █  ▄▀  ▄
 ▀▀▀   ▀▀▀  ▀▀▀▀▀        ▀▀▀ ▀▀▀ ▀▀▀▀▀
▀█▀▀▄ ▀█▀▀▄      ▀█▀▀▄                ▀              █  
 █  █  █▄▄▀       █▄▄▀ ▀█▄▀▄ ▄▀▀▀▄    █ ▄▀▀▀▄ ▄▀▀▀▄ ▀█▀▀
 █  █  █  █       █     █  ▀ █   █    █ █▀▀▀▀ █   ▄  █ ▄
▀▀▀▀  ▀▀▀▀       ▀▀▀   ▀▀▀    ▀▀▀  █  █  ▀▀▀   ▀▀▀    ▀ 
                                    ▀▀                  
Alex Searle, Bracken Peterson, Hung Lu, Paul Palacios         
'''
import shutil               #Help get Terminal Size
import sys                  #Help Get Cmd Line Args
import os                   #Read the Gemini API key from the environment
import time                 #Backoff between API-key retries
# Check for required dependencies
missing_packages = []

try:
    from google import genai    #Connect to Gemini API
except ImportError:
    missing_packages.append("google-genai")
try:
    import psycopg2             #to connect to PostgreSQL
except ImportError:
    missing_packages.append("psycopg2-binary")

if missing_packages:
    print("\n[ERROR] Missing required Python package(s):")
    for pkg in missing_packages:
        print(f"  - {pkg}")
    print("\nPlease install the missing dependency/dependencies using pip:")
    print(f"  pip install {' '.join(missing_packages)}\n")
    sys.exit(1)
import getpass              #get $USER and use it to connect to PostgreSQL

'''==GLOBAL VARS=='''
MODEL = "gemini-3.5-flash-lite"

# Sample questions shown to the user, drawn from the Phase 1 proposal.
# They give a new user runnable examples.
SAMPLE_QUESTIONS = [
    "Find products where USDA and Open Food Facts disagree on sodium by more than 20%",
    "Which brands have the most nutrition data conflicts between the two sources?",
    "Show breakfast products under 5g of sugar per 100g that both sources agree on",
    "Look up a product and show its sugar per serving from each source",
    "For a product reported by both sources, which source is more complete, and why?",
]

#check for debug -d flag in cmd line args
debug_mode = "-d" in sys.argv



''' ╭─╴╭─╴╭┬╮╷╭╮╷╷   ╶┬╴╭─╮╭─╮╷  ╭─╮   ╭─╮╭─╴╭─╴╶┬╴╷╭─╮╭╮╷                     
    │╶╮├╴ │││││╰┤│    │ │ ││ ││  ╰─╮   ╰─╮├╴ │   │ ││ ││╰┤   ╶─╴╶─╴╶─╴╶─╴╶─╴╶─╴
    ╰─╯╰─╴╵ ╵╵╵ ╵╵    ╵ ╰─╯╰─╯╰─╴╰─╯   ╰─╯╰─╴╰─╴ ╵ ╵╰─╯╵ ╵   ╶─╴╶─╴╶─╴╶─╴╶─╴╶─╴'''


def _is_select_only(query):
    """Allow only a single read-only SELECT (or WITH ... SELECT); block writes and stacked statements."""
    q = query.strip().rstrip(";").strip()
    if ";" in q:                      # no stacked statements
        return False
    low = q.lower()
    return low.startswith("select") or low.startswith("with")


def make_tools(cur):
    """
    Create Gemini tool functions that get the DB cursor(cur) passed as a paramter.

    Since the DB cursor is not json serializable, we create the tools with the cur object 
    by passing it to the overarching function starting the gemini api call.
    Gemini doesnt have to use or see the cursor obj.
    """

    
    def get_database_schema() -> str:
        """This tools executes a DB QUery that retreives the full database schema.
        Call this tool to understand the database structure before writing SQL queries.
        """
        schemaQuery = "SELECT table_name, column_name, data_type FROM information_schema.columns WHERE table_schema = 'public';"

        if debug_mode:
            print("[Tool Called] get_database_schema ...")
        cur.execute(schemaQuery)
        results = cur.fetchall()
        if debug_mode:
            print(f"[Tool Done] get_database_schema \n\tResults:\n{str(results)}")
        return str(results)


    def execute_sql(query: str) -> str:
        """Execute a single read-only SELECT query on the PostgreSQL database and return the results.

        The database session is read-only and only SELECT / WITH queries are accepted.

        Args:
            query: A single read-only PostgreSQL SELECT (or WITH ... SELECT) query string.
        """
        if debug_mode:
            print(f"[Tool Called] execute_sql: \n{query}")
        if not _is_select_only(query):
            msg = "[Rejected] Only a single read-only SELECT (or WITH ... SELECT) query is allowed."
            if debug_mode:
                print(f"[Tool Blocked] execute_sql: {msg}")
            return msg
        try:
            cur.execute(query)
            results = cur.fetchmany(200)
        except Exception as e:
            cur.connection.rollback()   # clear the aborted transaction so later tool calls still work
            err = f"[SQL Error] {e}".strip()
            if debug_mode:
                print(f"[Tool Done] execute_sql — {err}")
            return err   # hand the error back so Gemini can correct its query
        if debug_mode:
            print(f"[Tool Done] execute_sql — {len(results)} rows returned")
        return str(results)


    def verify_result(query: str, results_column_names: list[str]) -> str:
        """Verify a query before trusting its output.

        Checks (1) that the query is a single read-only SELECT, and (2) that it
        executes successfully against the database. A successful run proves every
        table and column the query *references* is real (PostgreSQL errors on an
        unknown name), so aggregates (COUNT, SUM) and descriptive output aliases
        such as 'conflict_count' are allowed.

        Args:
            query: The exact SQL query that produced the results.
            results_column_names: The column names from the query's result set
                (informational only; not required to match base-table columns).
        """
        if debug_mode:
            print(f"[Tool Called] verify_result:\n\tquery: {query}\n\tcolumns: {results_column_names}")

        if not _is_select_only(query):
            result = "NOT VERIFIED: query is not a single read-only SELECT"
            if debug_mode:
                print(f"[Tool Done] verify_result: {result}")
            return result

        # Re-run the query.
        # If it executes, every referenced table/column exists and the query is valid.
        try:
            cur.execute(query)
            cur.fetchmany(200)
            result = "VERIFIED: query is read-only and executed successfully against the database."
        except Exception as e:
            cur.connection.rollback()   # clear the aborted transaction for later tool calls
            result = f"NOT VERIFIED: query failed to execute: {e}".strip()
        if debug_mode:
            print(f"[Tool Done] verify_result: {result}")
        return result
    

    return get_database_schema, execute_sql, verify_result
#END GEMINI TOOLS SECTION /\/\/\/\


def _is_rate_limit(err):
    """True if the error looks like a rate limit / quota / overloaded condition we can retry."""
    s = str(err).lower()
    return any(t in s for t in ("429", "resource_exhausted", "rate limit",
                                "quota", "overloaded", "unavailable", "503"))


def load_api_keys():
    """Return the Gemini API key(s) to use, from the environment or a launch prompt.

    Reads GEMINI_API_KEYS (comma-separated for rate-limit rotation) or GEMINI_API_KEY.
    If neither is set, prompts the user to paste one. Get a free key at
    https://aistudio.google.com/apikey . Returns a list (may be empty if nothing given).
    """
    raw = os.environ.get("GEMINI_API_KEYS") or os.environ.get("GEMINI_API_KEY") or ""
    keys = [k.strip() for k in raw.split(",") if k.strip()]
    if not keys:
        print("\nNo Gemini API key found in the environment (GEMINI_API_KEY).")
        entered = input("Paste your Gemini API key (free at https://aistudio.google.com/apikey): ").strip()
        if entered:
            keys = [entered]
    return keys


def call_gemini(cur, userPrompt, api_keys):
    # Build tool functions that use the cursor object
    get_database_schema, execute_sql, verify_result = make_tools(cur)

    prompt = (
        f"You are a database assistant querying PostgreSQL.\n\n"
        f"User Request: {userPrompt}\n\n"
        "Instructions:\n"
        "1. Use the get_database_schema tool to retrive the postgreSQL schema.\n"
        "2. Formulate a single, precise SQL query directly matching the request.\n"
        "3. Execute the query using the execute_sql tool.\n"
        "4. Use the verify_result tool, passing it the SQL query and the result column names, to confirm the query is read-only and executes successfully.\n"
        "Rules You Must Follow and double check before using any tool:\n"
        "1. Format and present the final results of only a maximum of 100 rows clearly with column headers to the user. Use Logic to order the query by max or min by default, unless specified in the users query. \n"
        "2. Do NOT execute other exploratory queires besides the schema, and the user query\n"
        "3. You MAY use aggregates (COUNT, SUM, AVG) and descriptive column aliases (e.g. 'conflict_count') when the request calls for them. verify_result confirms the query runs against the real schema, so aliased and computed columns are fine - keep the counts/values the user asked for in your output.\n"
    )
    tools = [get_database_schema, execute_sql, verify_result]

    # Rotate across the available API keys: if one is rate-limited, try the next.
    # After all keys are exhausted in a pass, back off and retry a few times.
    last_err = None
    max_cycles = 3
    for cycle in range(max_cycles):
        for idx, key in enumerate(api_keys):
            try:
                client = genai.Client(api_key=key)
                chat = client.chats.create(model=MODEL, config={"tools": tools})
                if debug_mode:
                    print(f"[Gemini] key #{idx + 1}/{len(api_keys)} (pass {cycle + 1}) — sending prompt (15-30s with tool calls)...")
                response = chat.send_message(prompt)
                if debug_mode:
                    print("[Gemini] Response received.")
                return response
            except Exception as e:
                last_err = e
                if _is_rate_limit(e):
                    if debug_mode:
                        print(f"[Gemini] key #{idx + 1} rate-limited/unavailable — rotating to the next key.")
                    continue
                raise  # a real error - surface it
        wait = 30 * (cycle + 1)
        if debug_mode:
            print(f"[Gemini] all keys rate-limited; waiting {wait}s before retrying...")
        time.sleep(wait)

    raise RuntimeError(f"All {len(api_keys)} API key(s) were rate-limited after {max_cycles} passes. Last error: {last_err}")


def welcomePrint(columns):
    if(columns > 180):
        print("""                                                                                                                                                                    
                                                                                                                                                                 ▄▄ 
██     ██ ▄▄▄▄▄ ▄▄     ▄▄▄▄  ▄▄▄  ▄▄   ▄▄ ▄▄▄▄▄   ▄▄▄▄▄▄ ▄▄▄    ██████ ▄▄▄   ▄▄▄  ▄▄▄▄    ██████ ▄▄▄   ▄▄▄▄ ▄▄▄▄▄▄   ▄█████ ▄▄ ▄▄ ▄▄▄▄▄  ▄▄▄▄ ▄▄ ▄▄ ▄▄▄▄▄ ▄▄▄▄   ██ 
██ ▄█▄ ██ ██▄▄  ██    ██▀▀▀ ██▀██ ██▀▄▀██ ██▄▄      ██  ██▀██   ██▄▄  ██▀██ ██▀██ ██▀██   ██▄▄  ██▀██ ██▀▀▀   ██     ██     ██▄██ ██▄▄  ██▀▀▀ ██▄█▀ ██▄▄  ██▄█▄  ██ 
 ▀██▀██▀  ██▄▄▄ ██▄▄▄ ▀████ ▀███▀ ██   ██ ██▄▄▄     ██  ▀███▀   ██    ▀███▀ ▀███▀ ████▀   ██    ██▀██ ▀████   ██     ▀█████ ██ ██ ██▄▄▄ ▀████ ██ ██ ██▄▄▄ ██ ██  ▄▄ 
                                                                                                                                                                    """)
    elif (columns >= 144):
        print("""

█   █  ▄▄  █  ▄▄▄  ▄▄  ▄▄▄▄   ▄▄      ▄█▄   ▄▄      █▀▀▀  ▄▄   ▄▄   ▄▄█     █▀▀▀  ▄▄▄   ▄▄▄ ▄█▄      ▄▀▀▀ █▄▄   ▄▄   ▄▄▄ █  ▄  ▄▄  ▄ ▄▄ █ 
█▄▀▄█ █▀▀▀ █ █    █  █ █ █ █ █▀▀▀      █   █  █     █▀▀  █  █ █  █ █  █     █▀▀  █  █  █     █       █    █  █ █▀▀▀ █    █▄█  █▀▀▀ █▀   ▀ 
▀   ▀  ▀▀▀ ▀  ▀▀▀  ▀▀  ▀ ▀ ▀  ▀▀▀       ▀▀  ▀▀      ▀     ▀▀   ▀▀   ▀▀▀     ▀     ▀▀▀▀  ▀▀▀   ▀▀      ▀▀▀ ▀  ▀  ▀▀▀  ▀▀▀ ▀  ▀  ▀▀▀ ▀    ▀ 
                                                                                                                                          """)
    elif (columns >= 72):
        print("""
╷ ╷╭─╴╷  ╭─╴╭─╮╭┬╮╭─╴   ╶┬╴╭─╮   ╭─╴╭─╮╭─╴╶┬╴   ╭─╴╷ ╷╭─╴╭─╴╷╭ ╭─╴╭─╮╷
│╷│├╴ │  │  │ ││││├╴     │ │ │   ├╴ ├─┤│   │    │  ├─┤├╴ │  ├┴╮├╴ ├┬╯╵
╰┴╯╰─╴╰─╴╰─╴╰─╯╵ ╵╰─╴    ╵ ╰─╯   ╵  ╵ ╵╰─╴ ╵    ╰─╴╵ ╵╰─╴╰─╴╵ ╵╰─╴╵╰╴╵
    """)
    else:
        print("Welcome to Food Fact Checker!")




def _prompt(label, default):
    """Prompt for a connection setting, returning the typed value or the default on blank input."""
    val = input(f"{label} [{default}]: ").strip()
    return val or default


def connect2DB():
    print("\nPostgreSQL connection (press Enter to accept each default):")
    dbname = _prompt("Database name", "nutrition")
    user   = _prompt("PostgreSQL user", getpass.getuser())
    host   = _prompt("Host", "localhost")
    port   = _prompt("Port", "5432")
    try:
        conn = psycopg2.connect(
            dbname=dbname,
            user=user,
            host=host,
            port=port
        )
        conn.set_session(readonly=True)   # the agent may only read; blocks any INSERT/UPDATE/DELETE/DDL
        return conn
    except psycopg2.OperationalError as e:
        print('''                                    
▄▄▄▄▄ ▄▄▄▄  ▄▄▄▄   ▄▄▄  ▄▄▄▄  
██▄▄  ██▄█▄ ██▄█▄ ██▀██ ██▄█▄ 
██▄▄▄ ██ ██ ██ ██ ▀███▀ ██ ██ 
                              ''')
        print('Trouble connecting to DB, is your DB running?\nPlease Try again!')
        print('Here are the details: \n')
        print(f"\t{e}")
        sys.exit(1)




def print_samples():
    """List the proposal sample questions, numbered so the user can run one by number."""
    print("\nSample questions (type the number to run one):")
    for i, q in enumerate(SAMPLE_QUESTIONS, start=1):
        print(f"  {i}. {q}")


def print_help():
    """Explain what the program does, the commands, and the sample questions."""
    print("""
This is the Nutrition Fact Checker. Ask a plain English question about packaged
foods and an AI assistant will query the database (USDA FoodData Central and
Open Food Facts, matched by barcode) to answer it. It only reads the database.

Commands:
  <your question>   Ask anything about the products, nutrients, or source discrepancies
  1-5               Run one of the numbered sample questions below
  samples           Show the sample questions again
  help              Show this help text
  exit  /  quit     Leave the program

Debug Mode:
    run the main program with '-d' flag to activate debug mode to see gemini tool usage
    ex: python3 ff_checker.py -d
    """)
print_samples()


PROMPT = "\nAsk a question (number, 'samples', 'help', or 'exit')\n> "


def main():
    conn = None
    cur = None
    try:
        #get terminal size for visuals
        size = shutil.get_terminal_size(fallback=(60, 24))
        
        if debug_mode:
            print('DEBUG MODE')
            print(f"Width:  {size.columns} columns")
            print(f"Height: {size.lines} lines")

        #Print Welcome Sign based on terminal Size
        welcomePrint(size.columns)

        # Load the Gemini API key (from the environment or a prompt) before anything else.
        api_keys = load_api_keys()
        if not api_keys:
            print("\n[Error] No Gemini API key provided. Set GEMINI_API_KEY (or GEMINI_API_KEYS)")
            print("or paste one when prompted, then relaunch. Get a free key at https://aistudio.google.com/apikey")
            return

        #Prepare/Connect to DB and build neccesary objects (prompts for connection settings)
        conn = connect2DB()
        cur = conn.cursor()

        # Show the user how to use the tool right away, then keep taking questions
        # until they exit, so they never have to relaunch.
        print_help()

        while True:
            raw = input(PROMPT).strip()
            if not raw:
                continue

            low = raw.lower()
            if low in ("exit", "quit"):
                print("\nGoodbye! Closing connections and exiting...")
                break
            if low == "help":
                print_help()
                continue
            if low in ("samples", "sample", "examples"):
                print_samples()
                continue

            # A bare number runs the matching sample question.
            if raw.isdigit():
                n = int(raw)
                if 1 <= n <= len(SAMPLE_QUESTIONS):
                    userQueryPrompt = SAMPLE_QUESTIONS[n - 1]
                    print(f"\n[Sample {n}] {userQueryPrompt}")
                else:
                    print(f"Please pick a number between 1 and {len(SAMPLE_QUESTIONS)}, or type your own question (or 'help').")
                    continue
            else:
                userQueryPrompt = raw

            # Gemini uses the tools (get_database_schema, execute_sql, verify_result) via automatic
            # function calling, so response.text already contains the final formatted answer.
            try:
                geminiResponse = call_gemini(cur, userQueryPrompt, api_keys)
                if geminiResponse.text:
                    print(geminiResponse.text)
                else:
                    print("Gemini was unable to produce a final answer. Please try again.")
            except Exception as e:
                print("\n[Error] Something went wrong while contacting Gemini or running your query:")
                print(f"    {e}")
                print("Please try again (transient API/rate-limit issues often clear in 30-60s).")

    #close the connective vars cleanly
    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\nThe Program has been quit by the user... (Thats You! 🫵) \n\nClosing remaing connections and Exiting...")
        sys.exit(0)

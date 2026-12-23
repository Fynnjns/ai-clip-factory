import os
import json
import math
import sqlite3
import uuid

from pathlib import Path
from datetime import datetime
from contextlib import contextmanager
from zoneinfo import ZoneInfo

from dotenv import load_dotenv


# ==========================================
# KONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")

DATABASE_DIR = BASE_DIR / "database"
DATABASE_PATH = DATABASE_DIR / "budget.sqlite3"

TIMEZONE = ZoneInfo("Europe/Berlin")

DAILY_BUDGET = float(
    os.getenv("DAILY_BUDGET_USD", "0.50")
)

MONTHLY_BUDGET = float(
    os.getenv("MONTHLY_BUDGET_USD", "5.00")
)

VIDEO_BUDGET = float(
    os.getenv("MAX_COST_PER_SOURCE_VIDEO_USD", "0.10")
)

PRICES = {
    "gpt-5.4-mini": {
        "input": 0.75,
        "output": 4.50
    }
}

# Zusätzlicher Sicherheitspuffer
# für die Token-Kostenschätzung.

SAFETY_MARGIN = 1.20


# ==========================================
# BUDGET EXCEPTION
# ==========================================

class BudgetExceededError(RuntimeError):
    pass


# ==========================================
# BUDGET MANAGER
# ==========================================

class BudgetManager:

    def __init__(self):

        DATABASE_DIR.mkdir(
            parents=True,
            exist_ok=True
        )

        for value in [
            DAILY_BUDGET,
            MONTHLY_BUDGET,
            VIDEO_BUDGET
        ]:

            if not math.isfinite(value) or value < 0:

                raise ValueError(
                    "Ungültiges API-Budget."
                )

        self.initialize_database()

    # ======================================
    # DATENBANKVERBINDUNG
    # ======================================

    @contextmanager
    def connect(self):

        connection = sqlite3.connect(
            DATABASE_PATH,
            timeout=30
        )

        connection.row_factory = sqlite3.Row

        try:

            yield connection

            connection.commit()

        except Exception:

            connection.rollback()
            raise

        finally:

            connection.close()

    # ======================================
    # DATENBANK INITIALISIEREN
    # ======================================

    def initialize_database(self):

        with self.connect() as connection:

            connection.execute(
                "PRAGMA journal_mode=WAL"
            )

            connection.execute("""
                CREATE TABLE IF NOT EXISTS api_usage (

                    id TEXT PRIMARY KEY,

                    timestamp TEXT NOT NULL,

                    day TEXT NOT NULL,

                    month TEXT NOT NULL,

                    source_video TEXT NOT NULL,

                    agent TEXT NOT NULL,

                    model TEXT NOT NULL,

                    input_tokens INTEGER DEFAULT 0,

                    output_tokens INTEGER DEFAULT 0,

                    reserved_cost REAL NOT NULL,

                    actual_cost REAL DEFAULT 0,

                    status TEXT NOT NULL,

                    error TEXT

                )
            """)

            connection.execute("""
                CREATE INDEX IF NOT EXISTS
                idx_usage_day

                ON api_usage(day)
            """)

            connection.execute("""
                CREATE INDEX IF NOT EXISTS
                idx_usage_month

                ON api_usage(month)
            """)

            connection.execute("""
                CREATE INDEX IF NOT EXISTS
                idx_usage_video

                ON api_usage(source_video)
            """)

    # ======================================
    # ZEITINFORMATIONEN
    # ======================================

    def get_current_date(self):

        now = datetime.now(TIMEZONE)

        return {
            "timestamp": now.isoformat(),
            "day": now.strftime("%Y-%m-%d"),
            "month": now.strftime("%Y-%m")
        }

    # ======================================
    # MODELLPREISE
    # ======================================

    def get_prices(self, model):

        if model in PRICES:

            return PRICES[model]

        if model.startswith("gpt-5.4-mini-"):

            return PRICES["gpt-5.4-mini"]

        raise ValueError(
            f"Keine Preise für Modell {model} "
            "hinterlegt. API-Aufruf blockiert."
        )

    # ======================================
    # KOSTEN BERECHNEN
    # ======================================

    def calculate_cost(
        self,
        model,
        input_tokens,
        output_tokens
    ):

        if input_tokens < 0 or output_tokens < 0:

            raise ValueError(
                "Ungültiger Tokenverbrauch."
            )

        prices = self.get_prices(model)

        input_cost = (
            input_tokens
            / 1_000_000
            * prices["input"]
        )

        output_cost = (
            output_tokens
            / 1_000_000
            * prices["output"]
        )

        return input_cost + output_cost

    # ======================================
    # INPUT TOKENS LOKAL SCHÄTZEN
    # ======================================

    def estimate_input_tokens(
        self,
        instructions,
        input_data
    ):

        serialized = json.dumps(
            {
                "instructions": instructions,
                "input": input_data
            },
            ensure_ascii=False
        )

        # Bewusst konservative Schätzung.
        # Keine zusätzliche API-Anfrage.

        byte_count = len(
            serialized.encode("utf-8")
        )

        estimated_tokens = math.ceil(
            byte_count / 2
        )

        # Puffer für zusätzliche
        # interne Nachrichtenformatierung.

        return estimated_tokens + 512

    # ======================================
    # BISHERIGE AUSGABEN ERMITTELN
    # ======================================

    def get_spending(
        self,
        connection,
        source_video=None
    ):

        date = self.get_current_date()

        # Reservierte und unklare Aufrufe
        # werden vorsichtshalber mitgezählt.

        cost_expression = """
            CASE

                WHEN status IN (
                    'reserved',
                    'uncertain'
                )

                THEN reserved_cost

                ELSE actual_cost

            END
        """

        daily = connection.execute(
            f"""
                SELECT COALESCE(
                    SUM({cost_expression}),
                    0
                )

                FROM api_usage

                WHERE day = ?
            """,
            (date["day"],)
        ).fetchone()[0]

        monthly = connection.execute(
            f"""
                SELECT COALESCE(
                    SUM({cost_expression}),
                    0
                )

                FROM api_usage

                WHERE month = ?
            """,
            (date["month"],)
        ).fetchone()[0]

        video = 0.0

        if source_video is not None:

            video = connection.execute(
                f"""
                    SELECT COALESCE(
                        SUM({cost_expression}),
                        0
                    )

                    FROM api_usage

                    WHERE source_video = ?
                """,
                (source_video,)
            ).fetchone()[0]

        total = connection.execute(
            f"""
                SELECT COALESCE(
                    SUM({cost_expression}),
                    0
                )

                FROM api_usage
            """
        ).fetchone()[0]

        return {
            "daily": float(daily),
            "monthly": float(monthly),
            "video": float(video),
            "total": float(total)
        }

    # ======================================
    # BUDGET RESERVIEREN
    # ======================================

    def reserve(
        self,
        source_video,
        agent,
        model,
        instructions,
        input_data,
        max_output_tokens
    ):

        if type(max_output_tokens) is not int:

            raise ValueError(
                "max_output_tokens muss "
                "eine Ganzzahl sein."
            )

        if max_output_tokens <= 0:

            raise ValueError(
                "Ungültiges Output-Tokenlimit."
            )

        estimated_input = self.estimate_input_tokens(
            instructions,
            input_data
        )

        estimated_cost = (
            self.calculate_cost(
                model,
                estimated_input,
                max_output_tokens
            )
            * SAFETY_MARGIN
        )

        reservation_id = str(uuid.uuid4())

        source_video = str(source_video)

        with self.connect() as connection:

            # Verhindert, dass parallele Prozesse
            # gleichzeitig dasselbe Budget verwenden.

            connection.execute("BEGIN IMMEDIATE")

            date = self.get_current_date()

            spending = self.get_spending(
                connection,
                source_video
            )

            limits = [
                (
                    "Tagesbudget",
                    spending["daily"],
                    DAILY_BUDGET
                ),
                (
                    "Monatsbudget",
                    spending["monthly"],
                    MONTHLY_BUDGET
                ),
                (
                    "Videobudget",
                    spending["video"],
                    VIDEO_BUDGET
                )
            ]

            for name, used, limit in limits:

                if used + estimated_cost > limit:

                    raise BudgetExceededError(
                        f"{name} überschritten. "
                        f"Belegt: ${used:.6f}, "
                        f"Reservierung: "
                        f"${estimated_cost:.6f}, "
                        f"Limit: ${limit:.2f}"
                    )

            connection.execute(
                """
                    INSERT INTO api_usage (

                        id,
                        timestamp,
                        day,
                        month,
                        source_video,
                        agent,
                        model,
                        reserved_cost,
                        status

                    )

                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    reservation_id,
                    date["timestamp"],
                    date["day"],
                    date["month"],
                    source_video,
                    agent,
                    model,
                    estimated_cost,
                    "reserved"
                )
            )

        print(
            f"[BUDGET] Kosten reserviert: "
            f"${estimated_cost:.6f}"
        )

        return reservation_id

    # ======================================
    # TATSÄCHLICHEN TOKENVERBRAUCH SPEICHERN
    # ======================================

    def finalize(
        self,
        reservation_id,
        input_tokens,
        output_tokens
    ):

        with self.connect() as connection:

            connection.execute("BEGIN IMMEDIATE")

            reservation = connection.execute(
                """
                    SELECT *

                    FROM api_usage

                    WHERE id = ?
                """,
                (reservation_id,)
            ).fetchone()

            if reservation is None:

                raise ValueError(
                    "Reservierung nicht gefunden."
                )

            if reservation["status"] != "reserved":

                raise ValueError(
                    "Reservierung bereits abgeschlossen."
                )

            actual_cost = self.calculate_cost(
                reservation["model"],
                input_tokens,
                output_tokens
            )

            connection.execute(
                """
                    UPDATE api_usage

                    SET

                        input_tokens = ?,

                        output_tokens = ?,

                        actual_cost = ?,

                        status = 'completed'

                    WHERE id = ?
                """,
                (
                    input_tokens,
                    output_tokens,
                    actual_cost,
                    reservation_id
                )
            )

            spending = self.get_spending(
                connection,
                reservation["source_video"]
            )

        print(
            f"[BUDGET] Geschätzte tatsächliche Kosten: "
            f"${actual_cost:.6f}"
        )

        print(
            f"[BUDGET] Tagesverbrauch: "
            f"${spending['daily']:.6f} "
            f"/ ${DAILY_BUDGET:.2f}"
        )

        print(
            f"[BUDGET] Monatsverbrauch: "
            f"${spending['monthly']:.6f} "
            f"/ ${MONTHLY_BUDGET:.2f}"
        )

        print(
            f"[BUDGET] Videokosten: "
            f"${spending['video']:.6f} "
            f"/ ${VIDEO_BUDGET:.2f}"
        )

        if (
            actual_cost > reservation["reserved_cost"]
            or spending["daily"] > DAILY_BUDGET
            or spending["monthly"] > MONTHLY_BUDGET
            or spending["video"] > VIDEO_BUDGET
        ):

            print(
                "[BUDGET] WARNUNG: "
                "Kostenschätzung oder Budget überschritten."
            )

        return actual_cost

    # ======================================
    # UNKLARE API-AUFRUFE MARKIEREN
    # ======================================

    def mark_uncertain(
        self,
        reservation_id,
        error
    ):

        with self.connect() as connection:

            connection.execute(
                """
                    UPDATE api_usage

                    SET

                        status = 'uncertain',

                        error = ?

                    WHERE id = ?

                    AND status = 'reserved'
                """,
                (
                    str(error),
                    reservation_id
                )
            )

        print(
            "[BUDGET] API-Kosten konnten nicht "
            "sicher ermittelt werden."
        )

        print(
            "[BUDGET] Reservierung bleibt bestehen."
        )

    # ======================================
    # ABGESICHERTER OPENAI API-AUFRUF
    # ======================================

    def create_response(
        self,
        client,
        source_video,
        agent,
        **request
    ):

        # Dieser Manager unterstützt zunächst
        # ausschließlich textbasierte Requests.

        supported_parameters = {
            "model",
            "instructions",
            "input",
            "reasoning",
            "max_output_tokens",
            "store",
            "text"
        }

        unsupported = (
            set(request) - supported_parameters
        )

        if unsupported:

            raise ValueError(
                f"Nicht unterstützte API-Parameter: "
                f"{unsupported}"
            )

        model = request["model"]

        instructions = request.get(
            "instructions",
            ""
        )

        input_data = request.get(
            "input",
            ""
        )

        if not isinstance(instructions, str):

            raise ValueError(
                "Instructions müssen Text sein."
            )

        if not isinstance(input_data, str):

            raise ValueError(
                "Nur Text-Input wird unterstützt."
            )

        max_output_tokens = request.get(
            "max_output_tokens"
        )

        if max_output_tokens is None:

            raise ValueError(
                "max_output_tokens muss gesetzt sein."
            )

        reservation_id = self.reserve(
            source_video=source_video,
            agent=agent,
            model=model,
            instructions=instructions,
            input_data=input_data,
            max_output_tokens=max_output_tokens
        )

        try:

            # Automatische SDK-Wiederholungen
            # werden deaktiviert.

            response = (
                client
                .with_options(max_retries=0)
                .responses
                .create(**request)
            )

        except Exception as error:

            self.mark_uncertain(
                reservation_id,
                type(error).__name__
            )

            raise

        usage = response.usage

        if usage is None:

            self.mark_uncertain(
                reservation_id,
                "Missing token usage."
            )

            raise RuntimeError(
                "API-Antwort ohne Verbrauchsdaten. "
                "Pipeline wird vorsichtshalber gestoppt."
            )

        self.finalize(
            reservation_id,
            usage.input_tokens,
            usage.output_tokens
        )

        return response

    # ======================================
    # BUDGET ÜBERSICHT
    # ======================================

    def get_summary(
        self,
        source_video=None
    ):

        with self.connect() as connection:

            spending = self.get_spending(
                connection,
                source_video
            )

            counts = connection.execute(
                """
                    SELECT

                        status,

                        COUNT(*) AS count

                    FROM api_usage

                    GROUP BY status
                """
            ).fetchall()

        summary = {
            "daily": {
                "used": round(
                    spending["daily"], 6
                ),
                "limit": DAILY_BUDGET,
                "remaining": round(
                    max(
                        0,
                        DAILY_BUDGET - spending["daily"]
                    ),
                    6
                )
            },
            "monthly": {
                "used": round(
                    spending["monthly"], 6
                ),
                "limit": MONTHLY_BUDGET,
                "remaining": round(
                    max(
                        0,
                        MONTHLY_BUDGET
                        - spending["monthly"]
                    ),
                    6
                )
            },
            "total_tracked_usd": round(
                spending["total"], 6
            ),
            "api_calls": {
                row["status"]: row["count"]
                for row in counts
            }
        }

        if source_video is not None:

            summary["video"] = {
                "source": source_video,
                "used": round(
                    spending["video"], 6
                ),
                "limit": VIDEO_BUDGET,
                "remaining": round(
                    max(
                        0,
                        VIDEO_BUDGET - spending["video"]
                    ),
                    6
                )
            }

        return summary

    # ======================================
    # TERMINAL AUSGABE
    # ======================================

    def print_summary(
        self,
        source_video=None
    ):

        summary = self.get_summary(
            source_video
        )

        print("\n===================================")
        print("AI CLIP FACTORY – BUDGET MANAGER")
        print("===================================")

        print(
            f"Tagesverbrauch: "
            f"${summary['daily']['used']:.6f}"
        )

        print(
            f"Tagesbudget: "
            f"${DAILY_BUDGET:.2f}"
        )

        print(
            f"Verbleibend heute: "
            f"${summary['daily']['remaining']:.6f}"
        )

        print("-----------------------------------")

        print(
            f"Monatsverbrauch: "
            f"${summary['monthly']['used']:.6f}"
        )

        print(
            f"Monatsbudget: "
            f"${MONTHLY_BUDGET:.2f}"
        )

        print(
            f"Verbleibend diesen Monat: "
            f"${summary['monthly']['remaining']:.6f}"
        )

        print("-----------------------------------")

        print(
            f"Gesamte erfasste Kosten: "
            f"${summary['total_tracked_usd']:.6f}"
        )

        print(
            f"API-Aufrufe: "
            f"{summary['api_calls']}"
        )

        if source_video is not None:

            print("-----------------------------------")

            print(f"Quellvideo: {source_video}")

            print(
                f"Videokosten: "
                f"${summary['video']['used']:.6f}"
                f" / ${VIDEO_BUDGET:.2f}"
            )

        print(f"\nDatenbank: {DATABASE_PATH}")

        return summary


# ==========================================
# HAUPTPROGRAMM
# ==========================================

if __name__ == "__main__":

    import argparse

    parser = argparse.ArgumentParser(
        description="AI Clip Factory Budget Manager"
    )

    parser.add_argument(
        "--video",
        default=None
    )

    args = parser.parse_args()

    manager = BudgetManager()

    manager.print_summary(
        args.video
    )
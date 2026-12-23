import os
import time
import re
import json
import argparse
import requests

from pathlib import Path
from urllib.parse import urlparse
from dotenv import load_dotenv


# ============================================================
# CONFIGURATION
# ============================================================

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(dotenv_path=BASE_DIR / ".env")

GRAPH_API_VERSION = os.getenv(
    "INSTAGRAM_GRAPH_API_VERSION",
    "v26.0"
)

GRAPH_API_BASE = (
    f"https://graph.facebook.com/{GRAPH_API_VERSION}"
)


# ============================================================
# EXCEPTIONS
# ============================================================

class InstagramAPIError(RuntimeError):
    pass


# ============================================================
# INSTAGRAM PUBLISHER
# ============================================================

class InstagramPublisher:

    def __init__(self):

        self.account_id = os.getenv(
            "INSTAGRAM_ACCOUNT_ID",
            ""
        ).strip()

        self.access_token = os.getenv(
            "INSTAGRAM_ACCESS_TOKEN",
            ""
        ).strip()

        if not self.account_id:
            raise InstagramAPIError(
                "INSTAGRAM_ACCOUNT_ID fehlt in der .env."
            )

        if not self.account_id.isdigit():
            raise InstagramAPIError(
                "Ungültige Instagram Account ID."
            )

        if not self.access_token:
            raise InstagramAPIError(
                "INSTAGRAM_ACCESS_TOKEN fehlt in der .env."
            )

        self.session = requests.Session()


    # ========================================================
    # API REQUEST
    # ========================================================

    def request(
        self,
        method,
        endpoint,
        params=None,
        data=None
    ):

        url = (
            f"{GRAPH_API_BASE}/"
            f"{endpoint.lstrip('/')}"
        )

        headers = {
            "Authorization": f"Bearer {self.access_token}"
        }

        try:

            response = self.session.request(
                method=method,
                url=url,
                headers=headers,
                params=params,
                data=data,
                timeout=60,
                allow_redirects=False
            )

        except requests.RequestException:

            raise InstagramAPIError(
                "Verbindung zur Instagram API fehlgeschlagen."
            ) from None

        return self.parse_response(response)


    # ========================================================
    # RESPONSE HANDLING
    # ========================================================

    def parse_response(self, response):

        try:
            result = response.json()

        except ValueError:

            raise InstagramAPIError(
                f"Ungültige API-Antwort. "
                f"HTTP Status: {response.status_code}"
            ) from None

        if not isinstance(result, dict):

            raise InstagramAPIError(
                "Unerwartetes API-Antwortformat."
            )

        if not 200 <= response.status_code < 300 or "error" in result:

            safe_response = json.dumps(
                result,
                indent=4,
                ensure_ascii=False
            ).replace(
                self.access_token,
                "[REDACTED]"
            )

            print("META API - RAW ERROR RESPONSE:")
            print(safe_response)

            error = result.get("error", {})

            if isinstance(error, dict):

                message = str(
                    error.get(
                        "message",
                        "Unbekannter API-Fehler."
                    )
                )

                code = error.get("code")

                subcode = error.get(
                    "error_subcode"
                )

            else:

                message = str(error)

                code = None
                subcode = None

            message = message.replace(
                self.access_token,
                "[REDACTED]"
            )

            raise InstagramAPIError(
                f"Instagram API Fehler | "
                f"HTTP: {response.status_code} | "
                f"Code: {code} | "
                f"Subcode: {subcode} | "
                f"Message: {message}"
            )

        return result


    # ========================================================
    # ACCOUNT INFORMATION
    # ========================================================

    def get_account_info(self):

        return self.request(
            method="GET",
            endpoint=self.account_id,
            params={
                "fields": (
                    "id,"
                    "username,"
                    "name"
                )
            }
        )


    # ========================================================
    # PUBLISHING LIMIT
    # ========================================================

    def get_publishing_limit(self):

        return self.request(
            method="GET",
            endpoint=(
                f"{self.account_id}/"
                f"content_publishing_limit"
            ),
            params={
                "fields": "quota_usage,config"
            }
        )


    # ========================================================
    # CONNECTION TEST
    # ========================================================

    def test_connection(self):

        account = self.get_account_info()

        publishing_limit = self.get_publishing_limit()

        return {
            "success": True,
            "platform": "instagram",
            "api_version": GRAPH_API_VERSION,
            "account": account,
            "publishing_limit": publishing_limit
        }


    # ========================================================
    # CAPTION CLEANUP
    # ========================================================

    @staticmethod
    def prepare_caption(caption):

        caption = str(caption or "").strip()

        hashtags = re.findall(
            r"(?<!\w)#[\w]+",
            caption
        )

        unique_hashtags = []
        seen = set()

        for hashtag in hashtags:

            normalized = hashtag.lower()

            if normalized in seen:
                continue

            seen.add(normalized)

            unique_hashtags.append(hashtag)

        text = re.sub(
            r"(?<!\w)#[\w]+",
            "",
            caption
        ).strip()

        text = re.sub(
            r"[ \t]+",
            " ",
            text
        )

        hashtag_text = " ".join(
            unique_hashtags[:5]
        )

        max_text_length = (
            2200 - len(hashtag_text) - 2
        )

        text = text[:max_text_length].strip()

        result = "\n\n".join(
            part for part in (
                text,
                hashtag_text
            )
            if part
        )

        return result


    # ========================================================
    # VALIDATE LOCAL VIDEO
    # ========================================================

    @staticmethod
    def validate_video(video_path):

        path = Path(video_path).expanduser().resolve()

        if not path.exists():

            raise InstagramAPIError(
                "Videodatei wurde nicht gefunden."
            )

        if not path.is_file():

            raise InstagramAPIError(
                "Der angegebene Pfad ist keine Datei."
            )

        if path.suffix.lower() != ".mp4":

            raise InstagramAPIError(
                "Momentan werden nur MP4-Dateien unterstützt."
            )

        file_size = path.stat().st_size

        if file_size <= 0:

            raise InstagramAPIError(
                "Videodatei ist leer."
            )

        # Bewusst konservatives eigenes Limit
        max_file_size = 100 * 1024 * 1024

        if file_size > max_file_size:

            raise InstagramAPIError(
                "Videodatei überschreitet "
                "unser internes Limit von 100 MB."
            )

        return path


    # ========================================================
    # CREATE REEL MEDIA CONTAINER
    # ========================================================

    def create_reel_container(
        self,
        caption="",
        share_to_feed=True
    ):

        caption = self.prepare_caption(caption)

        result = self.request(
            method="POST",
            endpoint=f"{self.account_id}/media",
            data={
                "media_type": "REELS",
                "upload_type": "resumable",
                "caption": caption,
                "share_to_feed": (
                    "true"
                    if share_to_feed
                    else "false"
                )
            }
        )

        container_id = result.get("id")

        upload_uri = result.get("uri")

        if not container_id:

            raise InstagramAPIError(
                "Instagram hat keine Container-ID geliefert."
            )

        if not upload_uri:

            raise InstagramAPIError(
                "Instagram hat keine Upload-URI geliefert."
            )

        parsed_uri = urlparse(upload_uri)

        if (
            parsed_uri.scheme != "https"
            or parsed_uri.netloc != "rupload.facebook.com"
        ):

            raise InstagramAPIError(
                "Instagram hat eine unerwartete "
                "Upload-URI geliefert."
            )

        return {
            "container_id": str(container_id),
            "upload_uri": upload_uri,
            "caption": caption
        }


    # ========================================================
    # UPLOAD LOCAL VIDEO
    # ========================================================

    # ========================================================
    # UPLOAD LOCAL VIDEO
    # ========================================================

    def upload_video(
            self,
            upload_uri,
            video_path
    ):

        video_path = self.validate_video(video_path)

        parsed_uri = urlparse(upload_uri)

        if (
                parsed_uri.scheme != "https"
                or parsed_uri.netloc != "rupload.facebook.com"
        ):
            raise InstagramAPIError(
                "Ungültige Upload-URI."
            )

        file_size = video_path.stat().st_size

        headers = {
            "Authorization": f"OAuth {self.access_token}",
            "offset": "0",
            "file_size": str(file_size),
            "Content-Length": str(file_size),
            "Content-Type": "application/octet-stream",
            "Connection": "close"
        }

        print("\n" + "=" * 60)
        print("INSTAGRAM UPLOAD DIAGNOSTICS")
        print("=" * 60)

        print(f"Datei: {video_path.name}")
        print(f"Dateigröße: {file_size} Bytes")
        print(f"Dateigröße MB: {file_size / 1_000_000:.2f}")
        print(f"Upload Host: {parsed_uri.netloc}")
        print("Upload Offset: 0")
        print("Neue HTTP-Session: Ja")

        started_at = time.monotonic()

        try:

            with requests.Session() as upload_session:

                with open(video_path, "rb") as video_file:
                    response = upload_session.post(
                        upload_uri,
                        headers=headers,
                        data=video_file,
                        timeout=(30, 600),
                        allow_redirects=False
                    )

                    bytes_read = video_file.tell()

        except requests.RequestException as error:

            elapsed = time.monotonic() - started_at

            print(f"Upload-Dauer: {elapsed:.2f} Sekunden")
            print(f"Exception-Typ: {type(error).__name__}")

            raise InstagramAPIError(
                f"Videoübertragung fehlgeschlagen | "
                f"Typ: {type(error).__name__} | "
                f"Dauer: {elapsed:.2f}s | "
                f"Upload-Ergebnis muss geprüft werden."
            ) from None

        elapsed = time.monotonic() - started_at

        print(f"Upload-Dauer: {elapsed:.2f} Sekunden")
        print(f"HTTP-Status: {response.status_code}")
        print(f"Bytes aus Datei gelesen: {bytes_read}")
        print(f"Erwartete Dateigröße: {file_size}")

        print("\nTatsächliche Request-Header:")

        safe_headers = (
            "Content-Length",
            "Content-Type",
            "file_size",
            "offset",
            "Connection",
            "Transfer-Encoding"
        )

        for header in safe_headers:
            value = response.request.headers.get(
                header,
                "Nicht gesetzt"
            )

            print(f"{header}: {value}")

        print("\nMeta Response-Header:")

        for header in (
                "x-fb-trace-id",
                "x-fb-request-id",
                "x-fb-rev",
                "Retry-After"
        ):

            value = response.headers.get(header)

            if value:
                print(f"{header}: {value}")

        try:

            raw_result = response.json()

        except ValueError:

            raw_result = {}

        if isinstance(raw_result, dict):

            debug_info = raw_result.get("debug_info")

            if isinstance(debug_info, dict):
                safe_debug = json.dumps(
                    debug_info,
                    ensure_ascii=False
                ).replace(
                    self.access_token,
                    "[REDACTED]"
                )

                print("\nMETA DEBUG INFO:")
                print(safe_debug)

                print("=" * 60)

                raise InstagramAPIError(
                    f"Instagram Upload Fehler | "
                    f"HTTP: {response.status_code} | "
                    f"Debug: {safe_debug} | "
                    f"Dauer: {elapsed:.2f}s"
                )

        result = self.parse_response(response)

        if result.get("success") is not True:
            raise InstagramAPIError(
                "Instagram hat die erfolgreiche "
                "Videoübertragung nicht bestätigt."
            )

        print("Videoübertragung bestätigt.")
        print("=" * 60)

        return {
            "success": True,
            "file_name": video_path.name,
            "file_size_bytes": file_size,
            "upload_duration_seconds": round(elapsed, 2),
            "response": result
        }
    # ========================================================
    # CONTAINER STATUS
    # ========================================================

    def get_container_status(
        self,
        container_id
    ):

        return self.request(
            method="GET",
            endpoint=str(container_id),
            params={
                "fields": "id,status_code,status"
            }
        )


    # ========================================================
    # WAIT FOR VIDEO PROCESSING
    # ========================================================

    def wait_until_ready(
        self,
        container_id,
        timeout_seconds=600,
        poll_interval=60
    ):

        started_at = time.monotonic()

        while True:

            result = self.get_container_status(
                container_id
            )

            status = result.get(
                "status_code",
                "UNKNOWN"
            )

            print(
                f"Instagram Container "
                f"{container_id}: {status}"
            )

            if status == "FINISHED":

                return {
                    "success": True,
                    "container_id": container_id,
                    "status": status
                }

            if status in (
                "ERROR",
                "EXPIRED",
                "PUBLISHED"
            ):

                raise InstagramAPIError(
                    f"Container besitzt keinen "
                    f"veröffentlichbaren Status: {status}"
                )

            if status != "IN_PROGRESS":

                raise InstagramAPIError(
                    f"Unbekannter Container-Status: {status}"
                )

            elapsed = (
                time.monotonic() - started_at
            )

            if elapsed >= timeout_seconds:

                raise InstagramAPIError(
                    "Zeitlimit für die "
                    "Videoverarbeitung erreicht."
                )

            time.sleep(
                min(
                    poll_interval,
                    timeout_seconds - elapsed
                )
            )


    # ========================================================
    # PREPARE REEL WITHOUT PUBLISHING
    # ========================================================

    def prepare_reel(
        self,
        video_path,
        caption="",
        share_to_feed=True
    ):

        video_path = self.validate_video(
            video_path
        )

        print("Erstelle Instagram Media Container ...")

        container = self.create_reel_container(
            caption=caption,
            share_to_feed=share_to_feed
        )

        container_id = container["container_id"]

        print(
            f"Container erstellt: {container_id}"
        )

        print("Übertrage lokale Videodatei ...")

        upload = self.upload_video(
            upload_uri=container["upload_uri"],
            video_path=video_path
        )

        print("Video erfolgreich übertragen.")

        print("Überprüfe Instagram-Verarbeitung ...")

        self.wait_until_ready(
            container_id
        )

        return {
            "success": True,
            "platform": "instagram",
            "container_id": container_id,
            "file_name": video_path.name,
            "file_size_bytes": upload[
                "file_size_bytes"
            ],
            "caption": container["caption"],
            "status": "ready_to_publish",
            "published": False
        }


    # ========================================================
    # PUBLISH REEL
    # ========================================================

    def publish_reel(
        self,
        container_id,
        *,
        confirm_publication=False
    ):

        if confirm_publication is not True:

            raise InstagramAPIError(
                "Öffentliche Veröffentlichung "
                "wurde nicht ausdrücklich bestätigt."
            )

        current_status = self.get_container_status(
            container_id
        )

        if current_status.get("status_code") != "FINISHED":

            raise InstagramAPIError(
                "Der Container ist nicht "
                "zur Veröffentlichung bereit."
            )

        result = self.request(
            method="POST",
            endpoint=(
                f"{self.account_id}/media_publish"
            ),
            data={
                "creation_id": str(container_id)
            }
        )

        media_id = result.get("id")

        if not media_id:

            raise InstagramAPIError(
                "Instagram hat keine Media-ID "
                "zurückgegeben. "
                "Veröffentlichung muss geprüft werden."
            )

        return {
            "success": True,
            "platform": "instagram",
            "container_id": container_id,
            "platform_video_id": str(media_id),
            "published": True
        }


    # ========================================================
    # GET PUBLISHED MEDIA
    # ========================================================

    def get_media_info(
        self,
        media_id
    ):

        return self.request(
            method="GET",
            endpoint=str(media_id),
            params={
                "fields": (
                    "id,"
                    "media_type,"
                    "media_product_type,"
                    "permalink,"
                    "timestamp,"
                    "caption"
                )
            }
        )


# ============================================================
# COMMAND LINE INTERFACE
# ============================================================

def main():

    parser = argparse.ArgumentParser(
        description="AI Clip Factory Instagram Publisher"
    )

    parser.add_argument(
        "--test",
        action="store_true",
        help="Instagram API Verbindung testen"
    )

    parser.add_argument(
        "--prepare",
        type=str,
        help="Lokale MP4 übertragen, ohne Veröffentlichung"
    )

    parser.add_argument(
        "--status",
        type=str,
        help="Status eines Media Containers überprüfen"
    )

    parser.add_argument(
        "--caption",
        type=str,
        default=""
    )

    args = parser.parse_args()

    try:

        publisher = InstagramPublisher()

        if args.test:

            result = publisher.test_connection()

        elif args.status:

            result = publisher.get_container_status(
                args.status
            )

        elif args.prepare:

            result = publisher.prepare_reel(
                video_path=args.prepare,
                caption=args.caption
            )

        else:

            parser.print_help()
            return

        print()

        print("=" * 60)
        print("AI CLIP FACTORY - INSTAGRAM")
        print("=" * 60)

        print(
            json.dumps(
                result,
                indent=4,
                ensure_ascii=False
            )
        )

        print("=" * 60)

    except InstagramAPIError as error:

        print()

        print("INSTAGRAM ERROR:")
        print(str(error))

        raise SystemExit(1)


if __name__ == "__main__":
    main()
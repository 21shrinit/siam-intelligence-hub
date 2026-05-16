"""
scripts/00_download_data.py
===========================
Phase 1, step 4 of the build order.

WHAT THIS SCRIPT DOES
---------------------
1. Authenticates with the Kaggle API (using either ~/.kaggle/kaggle.json
   or KAGGLE_USERNAME / KAGGLE_KEY env vars from .env).
2. Downloads the ITSM Process Enhancement dataset
   (https://kaggle.com/datasets/vipulshahi/itsmprocess-enhancement).
3. Unzips it into data/raw/.
4. Verifies the expected CSV file is present and reports its size and row
   count so the user knows the download succeeded.

WHY A SEPARATE SCRIPT (NOT BAKED INTO data_pipeline.py)?
--------------------------------------------------------
Downloading is a one-time setup step. The data pipeline (step 5) runs many
times during development. Keeping them separate means:
  - Re-running the pipeline doesn't re-download 40MB every time.
  - If Kaggle auth fails, the error is in ONE script with ONE clear fix.
  - The pipeline doesn't depend on the kaggle library at all.

INTERVIEW NOTE
--------------
"This script is the first thing a teammate runs. So every error message
points to a fix, not a stack trace. If KAGGLE_USERNAME is missing, we
print the URL where you generate the key. If the dataset slug 404s, we
print the URL where you accept the dataset terms. The script's job is to
unblock the user, not just to fail."

HOW TO RUN
----------
  cd siam-intelligence-hub
  source .venv/bin/activate
  python scripts/00_download_data.py

EXPECTED SUCCESS OUTPUT
-----------------------
  [00_download_data] Authenticating with Kaggle…  OK
  [00_download_data] Downloading dataset 'vipulshahi/itsmprocess-enhancement'…  OK
  [00_download_data] Unzipping into .../data/raw …  OK
  [00_download_data] Verified Incidents_Service_Enhancements.csv (46 606 rows, 9.2 MB)
  [00_download_data] DONE.

WHAT TO DO IF IT FAILS
----------------------
- "Could not find KAGGLE_USERNAME / KAGGLE_KEY":
    Put your Kaggle key in ~/.kaggle/kaggle.json (chmod 600) OR add
    KAGGLE_USERNAME and KAGGLE_KEY to your .env file.
- "403 Forbidden" from Kaggle:
    Open the dataset URL in a browser and accept its terms once.
- "File not found after unzip":
    The dataset author renamed the CSV. Update KAGGLE_RAW_FILENAME in
    app/config.py to match the actual filename in data/raw/.
"""

from __future__ import annotations

import os
import sys
import zipfile
from pathlib import Path

# We add the project root to sys.path so this script can import from `app/`
# even when run as `python scripts/00_download_data.py`.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402  (import after sys.path tweak)


# ---------------------------------------------------------------------------
# Pretty printer — every line is prefixed so the user can grep the output.
# ---------------------------------------------------------------------------
def _log(message: str) -> None:
    """Single-place print so the prefix stays consistent."""
    print(f"[00_download_data] {message}")


# ---------------------------------------------------------------------------
# 1. Kaggle authentication
# ---------------------------------------------------------------------------
def _setup_kaggle_credentials() -> None:
    """
    Make sure the kaggle library can find credentials before we import it.

    The kaggle library reads, in priority order:
      1. ~/.kaggle/kaggle.json   (file with {"username": ..., "key": ...})
      2. KAGGLE_USERNAME and KAGGLE_KEY environment variables.

    If the user has only set the .env values, we mirror them into os.environ
    BEFORE importing the kaggle library — because the library checks for
    credentials at import time and will raise an OSError otherwise.
    """
    # If kaggle.json exists, the kaggle library will use it. We're done.
    kaggle_json = Path.home() / ".kaggle" / "kaggle.json"
    if kaggle_json.exists():
        _log(f"Found credentials at {kaggle_json}")
        return

    # Otherwise, fall back to env-var auth (which .env may have populated).
    user = os.getenv("KAGGLE_USERNAME")
    key = os.getenv("KAGGLE_KEY")
    if user and key:
        # The kaggle library reads these directly. No further action needed.
        _log("Using KAGGLE_USERNAME / KAGGLE_KEY from environment")
        return

    # No credentials anywhere — fail fast with a friendly fix.
    raise RuntimeError(
        "Kaggle credentials not found.\n"
        "  FIX (option A): create ~/.kaggle/kaggle.json with your key, then\n"
        "                  run:  chmod 600 ~/.kaggle/kaggle.json\n"
        "  FIX (option B): add KAGGLE_USERNAME and KAGGLE_KEY to .env\n"
        "  Generate a key at: https://www.kaggle.com/settings/account\n"
        "  (Account → API → Create New API Token)"
    )


# ---------------------------------------------------------------------------
# 2. Download + unzip
# ---------------------------------------------------------------------------
def _download_dataset() -> None:
    """
    Download the dataset zip from Kaggle and extract it into data/raw/.

    We import the KaggleApi lazily, INSIDE this function, because importing
    it at module top fires its credential check immediately. We want our
    own friendlier check (above) to run first.
    """
    # Lazy import — see docstring above for why.
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()  # raises if creds are bad

    config.RAW_DATA_DIR.mkdir(parents=True, exist_ok=True)

    _log(f"Downloading dataset '{config.KAGGLE_DATASET_SLUG}' …")
    # quiet=False → kaggle prints its own progress bar, which is helpful.
    # unzip=False → we unzip ourselves so we control where files land and
    # can give better error messages.
    api.dataset_download_files(
        dataset=config.KAGGLE_DATASET_SLUG,
        path=str(config.RAW_DATA_DIR),
        unzip=False,
        quiet=False,
        force=False,  # don't re-download if zip already exists
    )

    # The downloaded zip is named after the last segment of the slug.
    zip_path = config.RAW_DATA_DIR / "itsmprocess-enhancement.zip"
    if not zip_path.exists():
        # Some kaggle versions name it differently; pick whatever .zip we got.
        zips = list(config.RAW_DATA_DIR.glob("*.zip"))
        if not zips:
            raise FileNotFoundError(
                f"No zip file appeared in {config.RAW_DATA_DIR} after download. "
                "Check your network connection and Kaggle quota."
            )
        zip_path = zips[0]

    _log(f"Unzipping {zip_path.name} → {config.RAW_DATA_DIR} …")
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(config.RAW_DATA_DIR)

    _log("Unzip complete")


# ---------------------------------------------------------------------------
# 3. Verify the file we expected actually appeared
# ---------------------------------------------------------------------------
def _verify_download() -> None:
    """Check the expected CSV exists, is non-empty, and report basic stats."""
    if not config.RAW_CSV_PATH.exists():
        # Help the user find it if Kaggle renamed the file.
        present = sorted(p.name for p in config.RAW_DATA_DIR.iterdir())
        raise FileNotFoundError(
            f"Expected file not found: {config.RAW_CSV_PATH.name}\n"
            f"Files actually present in {config.RAW_DATA_DIR}:\n"
            f"  {present}\n"
            f"FIX: open app/config.py and update KAGGLE_RAW_FILENAME to match."
        )

    size_mb = config.RAW_CSV_PATH.stat().st_size / (1024 * 1024)

    # Cheap row count: count newlines without loading into pandas. This keeps
    # the script fast and pandas-free (the data pipeline owns pandas, not us).
    with config.RAW_CSV_PATH.open("rb") as fh:
        # Subtract 1 for the header row.
        row_count = sum(1 for _ in fh) - 1

    _log(
        f"Verified {config.RAW_CSV_PATH.name} "
        f"({row_count:,} rows, {size_mb:.1f} MB)"
    )

    # Sanity check: the dataset advertises ~46K rows. If we see drastically
    # fewer, something went wrong (partial download, wrong file, etc).
    if row_count < 1000:
        raise ValueError(
            f"CSV has only {row_count} rows — expected ~46 000. "
            "Download may be incomplete. Delete data/raw/* and retry."
        )


# ---------------------------------------------------------------------------
# 4. Orchestrator — runs the three steps in order with friendly errors.
# ---------------------------------------------------------------------------
def main() -> int:
    """Return shell exit code: 0 on success, non-zero on failure."""
    _log("Starting Kaggle download")
    config.ensure_directories()

    try:
        _log("Authenticating with Kaggle…")
        _setup_kaggle_credentials()

        _download_dataset()
        _verify_download()

    except RuntimeError as exc:
        # Our own friendly errors — print as-is, no scary traceback.
        _log(f"FAILED: {exc}")
        return 1
    except FileNotFoundError as exc:
        _log(f"FAILED: {exc}")
        return 2
    except Exception as exc:  # noqa: BLE001
        # Any other exception — show it clearly with type.
        _log(f"UNEXPECTED ERROR ({type(exc).__name__}): {exc}")
        _log("If this looks like a Kaggle auth or rate-limit issue, retry "
             "in a minute. Otherwise share the error above.")
        return 3

    _log("DONE.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

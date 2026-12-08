"""Gestione delle credenziali: un solo punto di lettura, nomi coerenti, messaggi chiari."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from atlas.config import CREDENTIAL_ENV, ConfigError, Settings, load_settings, require_bot_credentials

ROOT = Path(__file__).parents[1]
ALL_CRED_VARS = list(CREDENTIAL_ENV) + ["TELEGRAM_ALLOWED_USERS", "TELEGRAM_ADMIN_USERS", "TELEGRAM_TOKEN"]


@pytest.fixture
def clean_env(monkeypatch):
    saved = dict(os.environ)          # load_dotenv scrive in os.environ: va ripristinato tutto
    for k in list(os.environ):
        if k.startswith("ATLAS_") or k in ALL_CRED_VARS:
            monkeypatch.delenv(k, raising=False)
    yield monkeypatch
    os.environ.clear()
    os.environ.update(saved)


def test_official_names():
    assert CREDENTIAL_ENV == ("KRAKEN_API_KEY", "KRAKEN_API_SECRET", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")


def test_credentials_read_in_one_place_only():
    """Solo atlas/config.py legge variabili d'ambiente con credenziali."""
    readers = []
    for path in (ROOT / "atlas").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path.name == "config.py":
            continue
        for name in ALL_CRED_VARS:
            for call in (f'getenv("{name}"', f"getenv('{name}'", f'environ["{name}"]', f'environ.get("{name}"', f'_env("{name}"'):
                if call in text:
                    readers.append((path.name, name))
        assert "os.getenv(" not in text and "os.environ[" not in text and "os.environ.get(" not in text, path
    assert readers == []


def test_no_legacy_name_left_in_code_or_docs():
    hits = []
    for path in list((ROOT / "atlas").rglob("*.py")) + list((ROOT / "docs").glob("*.md")) + [ROOT / ".env.example", ROOT / "README.md", ROOT / "deploy" / "install.sh"]:
        if path.name == "config.py":
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            explains_rename = "vecchio nome" in line.lower() or "rinominat" in line.lower()
            if "TELEGRAM_TOKEN" in line.replace("TELEGRAM_BOT_TOKEN", "") and not explains_rename:
                hits.append(path.name)
    assert hits == []


def test_bot_stops_with_clear_message_for_each_missing_secret():
    with pytest.raises(ConfigError) as exc:
        require_bot_credentials(Settings())
    msg = str(exc.value)
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_ALLOWED_USERS"):
        assert f"Manca {name}" in msg
    assert "Codespaces" in msg and "Secrets" in msg
    # Kraken non è obbligatorio per il bot
    require_bot_credentials(Settings(telegram_token="1:x", telegram_chat_id="5", telegram_allowed_users=frozenset({5})))


def test_kraken_keys_must_come_in_pairs():
    with pytest.raises(ConfigError, match="Manca KRAKEN_API_SECRET"):
        Settings(kraken_api_key="chiave").validate()
    with pytest.raises(ConfigError, match="Manca KRAKEN_API_KEY"):
        Settings(kraken_api_secret="segreto").validate()


def test_legacy_telegram_token_name_explained(clean_env):
    clean_env.setenv("TELEGRAM_TOKEN", "111:vecchio")
    with pytest.raises(ConfigError, match="rinominata in TELEGRAM_BOT_TOKEN"):
        load_settings(env_file=None)


def test_example_values_are_rejected(clean_env, tmp_path):
    env = tmp_path / ".env"
    shutil.copy(ROOT / ".env.example", env)
    with pytest.raises(ConfigError, match="valore di esempio") as exc:
        load_settings(env_file=str(env))
    assert "TELEGRAM_BOT_TOKEN" in str(exc.value)


def test_env_example_loads_once_filled(clean_env, tmp_path):
    env = tmp_path / ".env"
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    text = text.replace("INSERISCI_QUI_IL_TOKEN_DI_BOTFATHER", "123:abc").replace("INSERISCI_QUI_IL_TUO_ID_NUMERICO", "42")
    env.write_text(text, encoding="utf-8")
    s = load_settings(env_file=str(env))
    require_bot_credentials(s)
    assert s.telegram_chat_id == "42" and s.telegram_allowed_users == frozenset({42}) and s.kraken_api_key is None


def test_env_vars_win_over_env_file(clean_env, tmp_path):
    """I Codespaces Secrets (variabili d'ambiente) hanno la precedenza sul file .env."""
    env = tmp_path / ".env"
    env.write_text("TELEGRAM_BOT_TOKEN=111:dal-file\nTELEGRAM_CHAT_ID=1\nTELEGRAM_ALLOWED_USERS=1\n")
    clean_env.setenv("TELEGRAM_BOT_TOKEN", "222:dai-secrets")
    assert load_settings(env_file=str(env)).telegram_token == "222:dai-secrets"


def test_run_command_exits_cleanly_without_secrets(tmp_path):
    env = {k: v for k, v in os.environ.items() if not (k.startswith("ATLAS_") or k in ALL_CRED_VARS)}
    env["ATLAS_DATA_DIR"] = str(tmp_path / "data")
    r = subprocess.run([sys.executable, "-m", "atlas", "run"], cwd=tmp_path, env={**env, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 2
    assert "Manca TELEGRAM_BOT_TOKEN" in r.stderr and "Codespaces" in r.stderr
    assert "Traceback" not in r.stderr + r.stdout


def test_gitignore_protects_secrets_and_personal_data():
    paths = [".env", ".env.local", "data/atlas.db", "data/paper_trades.json", "atlas/__pycache__/x.pyc", "x.pyc", "atlas-export.tar.gz"]
    r = subprocess.run(["git", "check-ignore", *paths], cwd=ROOT, capture_output=True, text=True)
    assert sorted(r.stdout.split()) == sorted(paths)
    assert subprocess.run(["git", "check-ignore", "-q", ".env.example"], cwd=ROOT).returncode == 1
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    assert not [t for t in tracked if "__pycache__" in t or t.endswith(".pyc") or t == ".env"]

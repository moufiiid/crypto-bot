"""End-to-end tests of install.sh / wizard.sh / stage.sh in a throw-away folder.
Docker, Binance, Telegram and apt are replaced by small fakes, so nothing real is touched."""
import json
import os
import pty
import re
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.geteuid() != 0 or not shutil.which("jq") or not shutil.which("git"),
                                reason="needs root, jq and git")
PROMPT = re.compile(rb"(Enter:|continue\.\.\.|\[Y/n\]|quit:|real money:|\(Enter = \d\):) $")
FAKE_CURL = r"""#!/usr/bin/env bash
a="$*"
case "$a" in
  *http_code*) printf 200;;
  *ifconfig.me*) printf 1.2.3.4;;
  *getMe*) echo '{"ok":true,"result":{"username":"my_bot"}}';;
  *getUpdates*) echo '{"ok":true,"result":[{"message":{"chat":{"id":42}}}]}';;
  *apiRestrictions*) n=$(cat "$T/n" 2>/dev/null || echo 0); echo $((n+1)) > "$T/n"
     [ "$n" = 0 ] && exit 0   # first answer is empty: must NOT be accepted as "withdrawals off"
     echo '{"enableWithdrawals":false,"enableFutures":true,"ipRestrict":true}';;
  *positionSide*) echo '{"dualSidePosition":false}';;
  *multiAssets*) echo '{"multiAssetsMargin":false}';;
  *balance*) echo '[{"asset":"USDT","balance":"120.0"}]';;
esac
"""
FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$T/docker.log"
case "$*" in *"ps --format"*) echo "freqtrade-futures Up 1 minute";; *backtesting*) echo "| Total profit % | 100% |";; esac
"""


def git(*a, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def box(tmp_path):
    src, bin_ = tmp_path / "origin", tmp_path / "bin"
    shutil.copytree(REPO, src, ignore=shutil.ignore_patterns(
        ".git", "data", "logs", "results", "*.sqlite*", "config.private.json", "config.futures.private.json", ".env",
        "backtest_results", "intel_out", "__pycache__", "*.zip"))
    shutil.rmtree(src / "user_data/intel", ignore_errors=True)
    git("init", "-q", "-b", "main", cwd=src)
    git("add", "-A", cwd=src)
    git("commit", "-q", "-m", "v2", cwd=src)
    bin_.mkdir()
    for name, body in {"curl": FAKE_CURL, "docker": FAKE_DOCKER, "sleep": "#!/bin/sh\n", "chown": "#!/bin/sh\n",
                       "apt-get": "#!/bin/sh\n", "ufw": "#!/bin/sh\n", "systemctl": "#!/bin/sh\n",
                       "timedatectl": "#!/bin/sh\n", "swapon": "#!/bin/sh\necho /swapfile\n",
                       "dpkg-reconfigure": "#!/bin/sh\n"}.items():
        (bin_ / name).write_text(body)
        (bin_ / name).chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "T": str(tmp_path),
           "REPO_URL": f"file://{src}", "BOT_DIR": str(tmp_path / "bot")}
    return tmp_path, src, env


def run_tty(cmd, env, cwd, answers):
    """Run with a real terminal, because the wizard reads from /dev/tty."""
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.execvpe(cmd[0], cmd, env)
    out, seen, todo = b"", 0, answers.splitlines(keepends=True)
    while True:
        try:
            chunk = os.read(fd, 65536)
        except OSError:
            break
        if not chunk:
            break
        out += chunk
        if todo and PROMPT.search(out[seen:]):  # answer each question only when it is asked
            time.sleep(0.05)
            seen = len(out)
            os.write(fd, todo.pop(0).encode())
    return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), out.decode(errors="replace")


def install(box, answers):
    tmp, src, env = box
    return run_tty(["bash", "-c", f"cat {REPO}/scripts/install.sh | bash"], env, tmp, answers)


def trades_db(bot, is_open):
    con = sqlite3.connect(bot / "user_data/tradesv3.futures.sqlite")
    con.execute("create table if not exists trades (id integer, is_open integer)")
    con.execute("delete from trades")
    con.execute("insert into trades values (1, ?)", (is_open,))
    con.commit()
    con.close()


FRESH = "tok\n\nKEY\nSECRET\n\n\ny\n"  # token, enter, key, secret, retry after empty reply, default mode, run backtest


def test_fresh_install_update_and_open_position_guard(box):
    tmp, src, env = box
    bot = tmp / "bot"
    code, out = install(box, FRESH)
    assert code == 0 and "All set." in out, out
    assert "no valid answer from Binance" in out  # the empty reply was refused
    priv = json.loads((bot / "user_data/config.private.json").read_text())
    assert priv["exchange"] == {"key": "KEY", "secret": "SECRET"} and priv["telegram"]["chat_id"] == "42"
    assert "SECRET" not in out and "STAGE=dry" in (bot / ".env").read_text()
    assert json.loads((bot / "user_data/intel/pairlist_futures.json").read_text())["source"] == "bootstrap"
    assert "--force-recreate" in (tmp / "docker.log").read_text()

    assert "PROFILE=bold" in (bot / ".env").read_text()
    log = (tmp / "docker.log").read_text()
    assert "config.profile-bold.json" in log and "SUI/USDT:USDT" in log  # backtest uses the chosen mode's coins

    # mode max with real money needs an explicit sentence
    for typed, code_want in (("yes\n", 1), ("I CAN LOSE IT ALL\n", 0)):
        code, out = run_tty(["bash", str(bot / "scripts/stage.sh"), "tiny", "max"], env, tmp, typed)
        assert code == code_want, out
        assert ("PROFILE=max" in (bot / ".env").read_text()) == (code == 0)
    code, out = run_tty(["bash", str(bot / "scripts/stage.sh"), "dry", "nonsense"], env, tmp, "")
    assert code == 1 and "unknown risk mode" in out
    run_tty(["bash", str(bot / "scripts/stage.sh"), "dry", "bold"], env, tmp, "")

    # later: live, with an open position, daily files rewritten, one config edited by hand, new version online
    env_file = bot / ".env"
    env_file.write_text(env_file.read_text().replace("STAGE=dry", "STAGE=full"))
    (bot / "user_data/intel/pairlist_futures.json").write_text('{"pairs": ["HYPE/USDT:USDT"], "source": "coingecko+binance"}')
    cfg = bot / "user_data/config.futures.json"
    cfg.write_text(cfg.read_text().replace('"max_open_trades": 6', '"max_open_trades": 2'))
    (src / "NEW").write_text("x")
    git("add", "-A", cwd=src)
    git("commit", "-q", "-m", "v3", cwd=src)
    trades_db(bot, 1)
    code, out = install(box, "")
    assert code == 1 and "1 open position" in out and not (bot / "NEW").exists()
    assert "STAGE=full" in env_file.read_text()
    code, out = run_tty(["bash", str(bot / "scripts/stage.sh"), "dry"], env, tmp, "")
    assert code == 1 and "STOPPED" in out and "STAGE=full" in env_file.read_text()

    # position closed -> update works, keys kept, edits stashed, back in paper mode
    trades_db(bot, 0)
    code, out = install(box, "y\ny\n1\ny\n")
    assert code == 0 and "All set." in out, out
    assert (bot / "NEW").exists() and "STAGE=dry" in env_file.read_text() and "PROFILE=steady" in env_file.read_text()
    assert json.loads((bot / "user_data/config.private.json").read_text()) == priv
    assert "set aside" in out and '"max_open_trades": 6' in cfg.read_text()
    assert json.loads((bot / "user_data/intel/pairlist_futures.json").read_text())["source"] == "bootstrap"


def test_update_from_old_version_that_tracked_daily_files(box):
    """Old releases had the daily coin list in git, which made `git pull` fail."""
    tmp, src, env = box
    bot = tmp / "bot"
    git("checkout", "-q", "-b", "v2", cwd=src)
    git("checkout", "-q", "--orphan", "old", cwd=src)
    (src / "user_data/intel").mkdir(parents=True)
    (src / "user_data/intel/pairlist_futures.json").write_text('{"pairs": []}')
    git("add", "-f", "-A", cwd=src)
    git("commit", "-q", "-m", "old", cwd=src)
    git("branch", "-f", "main", "old", cwd=src)
    git("checkout", "-q", "main", cwd=src)
    subprocess.run(["git", "clone", "-q", "--depth", "1", env["REPO_URL"], str(bot)], check=True)
    (bot / "user_data/intel/pairlist_futures.json").write_text('{"pairs": ["HYPE/USDT:USDT"], "source": "coingecko+binance"}')
    git("rm", "-q", "--cached", "user_data/intel/pairlist_futures.json", cwd=src)
    git("commit", "-q", "-m", "new", cwd=src)
    code, out = install(box, FRESH)
    assert code == 0 and "All set." in out, out
    assert json.loads((bot / "user_data/intel/pairlist_futures.json").read_text())["source"] == "bootstrap"


def test_copy_without_git_is_kept_and_keys_move_over(box):
    tmp, src, env = box
    old = tmp / "bot"
    (old / "user_data").mkdir(parents=True)
    (old / "user_data/config.private.json").write_text(json.dumps(
        {"exchange": {"key": "K", "secret": "S"}, "telegram": {"token": "t", "chat_id": "42"}}))
    (old / ".env").write_text("COMPOSE_PROFILES=futures\nSTAGE=dry\n")
    code, out = install(box, "y\ny\n\n\ny\n")
    assert code == 0 and "All set." in out, out
    assert json.loads((old / "user_data/config.private.json").read_text())["exchange"]["key"] == "K"
    assert list(tmp.glob("bot.old-*"))

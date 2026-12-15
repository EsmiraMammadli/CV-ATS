"""Isolated browser test with real API and simulated Oracle transport."""

import os
import time
import socket
import secrets
import threading
import tempfile
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cryptography.fernet import Fernet
from playwright.sync_api import sync_playwright

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)

    password = secrets.token_urlsafe(24) + "Aa1!"

    os.environ.update({
        "DB_PATH": str(root / "ats.db"),
        "DATABASE_URL": "",
        "UPLOAD_DIR": str(root / "uploads"),
        "BACKUP_DIR": str(root / "backups"),
        "BACKUP_ENABLED": "0",
        "BACKUP_OCI_ENABLED": "1",
        "BACKUP_OCI_REGION": "test",
        "BACKUP_OCI_NAMESPACE": "test",
        "BACKUP_OCI_BUCKET": "test",
        "BACKUP_ENCRYPTION_KEY":
            Fernet.generate_key().decode(),
        "ADMIN_PASSWORD": password,
        "SECRET_KEY": secrets.token_hex(32),
        "AUTO_DECISIONS": "0",
        "AUTO_INTERVIEW_STAGE": "0",
        "COOKIE_SECURE": "0",
        "TRUST_PROXY": "0",
    })

    os.environ.pop("BACKUP_OFFSITE_DIR", None)

    Path(os.environ["UPLOAD_DIR"]).mkdir()

    import db
    import backup
    import backup_crypto
    import durable
    import oracle_storage

    # Prevent background processing during browser assertions.
    durable.loop = lambda *args, **kwargs: None
    durable.kick = lambda *args, **kwargs: None

    calls = []

    def simulated_upload(path):
        assert backup_crypto.verify(path)
        calls.append(path)
        return {"duplicate": False}

    oracle_storage.upload = simulated_upload

    import main
    import uvicorn

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]

    base = f"http://127.0.0.1:{port}"

    config = uvicorn.Config(
        main.app,
        log_level="warning",
    )

    server = uvicorn.Server(config)

    thread = threading.Thread(
        target=lambda: server.run(sockets=[sock]),
        daemon=True,
    )

    thread.start()

    try:
        deadline = time.monotonic() + 30

        while not server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("Test server startup timeout")
            time.sleep(0.1)

        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.environ.get("CVATS_CHROMIUM"),
                args=["--no-sandbox"],
                timeout=30000,
            )

            try:
                for width, height in [
                    (1440, 900),
                    (390, 844),
                ]:
                    archive = Path(backup.run())

                    with db.conn() as c:
                        c.execute(
                            "UPDATE operation_queue "
                            "SET state='failed', attempts=4, "
                            "error='SimulatedTimeout', payload='{}' "
                            "WHERE op_key=?",
                            ("oracle-backup:" + archive.name,),
                        )

                    page = browser.new_page(
                        viewport={
                            "width": width,
                            "height": height,
                        }
                    )

                    errors = []
                    page.on(
                        "pageerror",
                        lambda e: errors.append(str(e))
                    )

                    page.goto(base + "/")

                    page.locator("#un").fill("admin")
                    page.locator("#pw").fill(password)
                    page.locator("#btnLogin").click()

                    page.locator("#login").wait_for(
                        state="hidden",
                        timeout=15000,
                    )

                    button = page.locator("#btnBackup")

                    if width < 600 and not button.is_visible():
                        page.locator("#sideToggle").click()

                    button.wait_for(
                        state="visible",
                        timeout=15000,
                    )

                    button.scroll_into_view_if_needed()
                    button.click()

                    retry = page.locator("#backupRetryBtn")

                    retry.wait_for(
                        state="visible",
                        timeout=15000,
                    )

                    assert retry.is_enabled()

                    assert page.locator(
                        "#modal"
                    ).get_by_text(
                        "SimulatedTimeout",
                        exact=True,
                    ).is_visible()

                    print(
                        f"FAILED_JOB_VISIBLE_{width}=OK",
                        flush=True,
                    )

                    page.once(
                        "dialog",
                        lambda dialog: dialog.accept()
                    )

                    with page.expect_response(
                        lambda r:
                            r.url.endswith(
                                "/api/backup/oracle/retry"
                            )
                            and r.request.method == "POST",
                        timeout=30000,
                    ) as response:
                        retry.click()

                    assert response.value.status == 200

                    result = response.value.json()

                    assert result["queued"] == 1, result
                    assert result["missing"] == 0, result

                    with db.conn() as c:
                        row = c.execute(
                            "SELECT * FROM operation_queue "
                            "WHERE op_key=?",
                            ("oracle-backup:" + archive.name,),
                        ).fetchone()

                    assert row["state"] == "pending"
                    assert row["attempts"] == 0
                    assert row["error"] is None

                    print(
                        f"MANUAL_RETRY_QUEUED_{width}=OK",
                        flush=True,
                    )

                    previous_calls = len(calls)

                    assert durable.run_once()

                    assert len(calls) == previous_calls + 1

                    with db.conn() as c:
                        row = c.execute(
                            "SELECT state, attempts "
                            "FROM operation_queue "
                            "WHERE op_key=?",
                            ("oracle-backup:" + archive.name,),
                        ).fetchone()

                    assert row["state"] == "done"
                    assert row["attempts"] == 1

                    page.locator(
                        "#backupRefreshBtn"
                    ).click()

                    page.wait_for_function(
                        """() => {
                            const b = document.querySelector(
                                '#backupRetryBtn'
                            );
                            return b && b.disabled;
                        }""",
                        timeout=15000,
                    )

                    status = page.request.get(
                        base + "/api/backup/status"
                    ).json()

                    assert status["oracle"]["failed"] == 0
                    assert status["oracle"]["pending"] == 0

                    assert not errors, errors

                    print(
                        f"RETRY_COMPLETED_{width}=OK",
                        flush=True,
                    )

                    page.close()

            finally:
                browser.close()

    finally:
        server.should_exit = True
        thread.join(timeout=15)

print("ACTIVE_ORACLE_RETRY_BROWSER=PASSED")

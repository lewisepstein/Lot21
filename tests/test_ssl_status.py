from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from agent_module import agent


def _cert(days):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Let's Encrypt")])
    now = datetime.now(timezone.utc)
    return (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=days, hours=1))
            .sign(key, hashes.SHA256()))


def test_next_renewal_matches_script_rule():
    # Script renews when floor(days left) <= 30 at the 03:00 run.
    now = datetime(2026, 12, 11, 16, 0)
    expires = datetime(2027, 2, 9, 12, 58)
    run = agent.ssl_next_renewal(expires, now)
    assert run == datetime(2027, 1, 10, 3, 0)
    assert (expires - run).days == 30 and (expires - (run - timedelta(days=1))).days == 31
    # already inside the window: the very next daily run
    assert agent.ssl_next_renewal(datetime(2026, 12, 20), now) == datetime(2026, 12, 12, 3, 0)
    # before 03:00 today: today's run
    assert agent.ssl_next_renewal(datetime(2026, 12, 20), datetime(2026, 12, 11, 1, 0)) == datetime(2026, 12, 11, 3, 0)


def test_parse_log():
    lines = [
        "2027-01-09 03:00:01 Certificate expires Feb  9 12:58:28 2027 GMT (31 days left)",
        "2027-01-10 03:00:01 Certificate expires Feb  9 12:58:28 2027 GMT (30 days left)",
        "Saving debug log to /var/log/letsencrypt/letsencrypt.log",
        "2027-01-10 03:00:20 Renewed: now expires Apr 10 02:00:00 2027 GMT - nginx reloaded",
    ]
    out = agent.ssl_parse_log(lines)
    assert out["last_check"] == datetime(2027, 1, 10, 3, 0, 1)
    assert out["last_renewed"] == datetime(2027, 1, 10, 3, 0, 20)
    assert out["result_level"] == "ok" and out["last_result"] == "Renewed successfully"
    out = agent.ssl_parse_log(lines + ["2027-01-11 03:00:01 Certificate expires Feb  9 12:58:28 2027 GMT (29 days left)",
                                       "2027-01-11 03:00:09 ERROR: certbot failed - check the lines above"])
    assert out["result_level"] == "bad" and out["last_result"].startswith("ERROR")
    assert agent.ssl_parse_log([])["last_check"] is None


def test_ssl_status(monkeypatch, tmp_path):
    log = tmp_path / "ssl.log"
    log.write_text(datetime.now().strftime("%Y-%m-%d %H:%M:%S") + " Certificate expires x (45 days left)\n")
    monkeypatch.setattr(agent, "SSL_LOG", str(log))
    monkeypatch.setattr(agent, "_read_live_cert", lambda d: _cert(45))
    info = agent.ssl_status()
    assert info["days_left"] == 45 and info["issuer"] == "Let's Encrypt"
    assert info["next_renewal"] > datetime.now() and info["check_missing"] is False


def test_ssl_status_unreachable_and_no_log(monkeypatch, tmp_path):
    def boom(d):
        raise OSError("timed out")
    monkeypatch.setattr(agent, "_read_live_cert", boom)
    monkeypatch.setattr(agent, "SSL_LOG", str(tmp_path / "missing.log"))
    info = agent.ssl_status()
    assert "timed out" in info["error"] and info["check_missing"] is True and info["log"] == []

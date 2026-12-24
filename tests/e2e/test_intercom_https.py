"""HTTPS between an intercom and entry-link (audits ENT-B-2), with the real `entry-link` and the simulated intercom: switched on per intercom, without a
moment in which the door cannot be opened from a call, and afterward the key counts in no other way."""
from __future__ import annotations

import datetime as dt
import ipaddress
import os
import signal
import socket
import ssl
import threading
import time

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app import akuvox
from demo_sim.intercom import Intercom, http_get
from test_end_to_end import (DOOR1, INTERCOM_SECRET, at, binary, claim, front_and_side, local, mode, send, topics, until, walk_through, world)  # noqa: F401

CALL = f"/v1/event?intercom=ic-front&key={INTERCOM_SECRET}&kind=call_start"
RELAY = f"/v1/relay?intercom=ic-front&key={INTERCOM_SECRET}"


def switch(w, cid, on=True, **over):
    """The settings after somebody switched HTTPS on (or off) at the front door's intercom."""
    settings = front_and_side(w, cid, **over)
    for i in settings["intercoms"]:
        i.pop("tls", None)
        if on:
            i["tls"] = True
    send(w, cid, settings)
    if on:
        until(lambda: certificate(w, cid), "the certificate in the inventory", timeout=30)


def certificate(w, cid):
    return w.cloud.store.get(cid).inventory.certificate


def secure(w, path, pem, host="127.0.0.1"):
    """A request over HTTPS by a client that accepts only this certificate, for this address."""
    r = httpx.get(f"https://{host}:{w.local_port}{path}", verify=ssl.create_default_context(cadata=pem), timeout=10)
    return r.status_code, r.text


@pytest.fixture()
def front(world):
    w = world
    w.cid = claim(w)
    at(w, "2026-11-15 10:00")                                   # Sunday: the front door is locked
    return w


def test_an_intercom_moves_to_https_and_its_key_counts_in_no_other_way(front):
    w, cid = front, front.cid
    send(w, cid, front_and_side(w, cid))
    assert certificate(w, cid) == ""
    with pytest.raises(httpx.ConnectError):                      # not on: no answer in clear to somebody who asks for HTTPS either
        httpx.get(f"https://127.0.0.1:{w.local_port}/health", verify=False, timeout=5)
    switch(w, cid)
    pem = certificate(w, cid)
    assert secure(w, "/health", pem)[0] == 200
    cert = x509.load_pem_x509_certificate(pem.encode())
    assert cert.not_valid_before_utc.year == 2020 and cert.not_valid_after_utc.year == 2049          # no clock here can be trusted
    assert "PRIVATE" not in pem and oct((w.state / "local-tls.pem").stat().st_mode)[-3:] == "600"
    # Until the intercom has its new settings, plain HTTP still opens the door.
    assert local(w, CALL)[0] == 200 and local(w, RELAY) == (200, "opened")
    walk_through(w, DOOR1)
    assert secure(w, CALL, pem)[0] == 200 and secure(w, RELAY, pem) == (200, "opened") and mode(w, DOOR1) == "Accessed"
    walk_through(w, DOOR1)
    # From its first request over HTTPS on, whoever read the key before cannot use it any more.
    assert local(w, CALL) == local(w, RELAY) == (403, "this intercom uses HTTPS")
    assert mode(w, DOOR1) == "Locked"
    until(lambda: topics(w, cid).count("PhotonEntry/Intercom/Encrypted") == 1 and "PhotonEntry/Intercom/Refused" in topics(w, cid), "the events")
    events = {e.topic: e for e in w.cloud.store.events(cid)}
    assert events["PhotonEntry/Intercom/Encrypted"].source["IntercomId"] == "ic-front"
    assert events["PhotonEntry/Intercom/Refused"].data == {"Reason": "not_encrypted", "Peer": "127.0.0.1"}
    # The wrong key is wrong over HTTPS too, and an intercom that was not switched is not touched.
    assert secure(w, CALL.replace(INTERCOM_SECRET, "guess"), pem)[0] == 401
    # A restart with the cloud away changes nothing: the same certificate, and no way back to plain HTTP.
    w.cloud.stop()
    w.proc.send_signal(signal.SIGTERM)
    w.proc.wait(8)
    w.proc = w.start_link()
    until(lambda: _up(w, pem), "HTTPS after the restart, without the cloud")
    assert local(w, RELAY)[0] == 403
    assert secure(w, CALL, pem)[0] == 200 and secure(w, RELAY, pem) == (200, "opened")
    walk_through(w, DOOR1)
    w.cloud.start()
    # Switched off: plain HTTP counts again.
    switch(w, cid, on=False)
    until(lambda: local(w, CALL)[0] == 200, "plain HTTP again")
    assert secure(w, "/health", pem)[0] == 200                   # and HTTPS too, for as long as the intercom has not heard of it
    until(lambda: certificate(w, cid) == "", "an inventory that an older cloud could read")
    assert local(w, RELAY) == (200, "opened")


def _up(w, pem):
    try:
        return secure(w, "/health", pem)[0] == 200
    except httpx.HTTPError:
        return False


class Imposter:
    """Somebody on the building's network who answers in the controller's place, with a certificate of their own."""

    def __init__(self, tmp_path) -> None:
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PhotonEntry entry-link")])
        now = dt.datetime(2020, 1, 1)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(7).not_valid_before(now)
                .not_valid_after(dt.datetime(2049, 1, 1)).add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
                .add_extension(x509.BasicConstraints(True, 0), True).sign(key, hashes.SHA256()))
        path = tmp_path / "imposter.pem"
        path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
                         + cert.public_bytes(serialization.Encoding.PEM))
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(path)
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port, self.heard = self.server.getsockname()[1], b""
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            try:
                c, _ = self.server.accept()
            except OSError:
                return
            try:
                with self.ctx.wrap_socket(c, server_side=True) as t:
                    self.heard += t.recv(4096)
                    t.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            except (ssl.SSLError, OSError):
                pass


def test_a_pinned_intercom_opens_the_door_and_tells_nobody_else_its_key(front, tmp_path):
    w, cid = front, front.cid
    switch(w, cid)
    pem = certificate(w, cid)
    files = {akuvox.certificate_name(pem): pem, **{f"ca-{n}.pem": c for n, c in enumerate(akuvox.authorities(), start=1)}}

    def intercom(mode_, port):
        text = akuvox.render(akuvox.Device(id="ic-front", name="Front", relay_target=f"127.0.0.1:{port}", relay_secret=INTERCOM_SECRET, admin_password="x",
                                           provision_url="https://prov.example/provision/v1/tok/", relay_tls=mode_, certificate=pem))
        i = Intercom("ic-front", "0C1105AABBCC", "https://prov.example/provision/v1/tok/", get=http_get,
                     fetch=lambda url: files.get(url.rsplit("/", 1)[1], text))
        assert i.provision_now()
        return i
    i = intercom("pinned", w.local_port)
    assert i.trusted[0] == pem and len(i.trusted) == 3
    assert i.call_start("101") == 200 and i.unlock() == 200 and mode(w, DOOR1) == "Accessed"
    fake = Imposter(tmp_path)
    assert intercom("pinned", fake.port).unlock() == 0 and fake.heard == b""
    # Without the pin nobody can listen, but somebody in between still can: that is why there are two steps.
    assert intercom("on", fake.port).unlock() == 200 and INTERCOM_SECRET.encode() in fake.heard
    fake.server.close()


def test_a_new_address_gets_a_new_certificate_for_the_same_key_and_a_damaged_file_a_new_one(front):
    w, cid = front, front.cid
    switch(w, cid)
    first = x509.load_pem_x509_certificate(certificate(w, cid).encode())

    def restart(**env):
        w.proc.send_signal(signal.SIGTERM)
        w.proc.wait(8)
        w.proc = w.start_link(**env)
    restart(ENTRY_LINK_LOCAL_BIND="127.0.0.2")
    until(lambda: certificate(w, cid) and x509.load_pem_x509_certificate(certificate(w, cid).encode()) != first, "the new certificate", timeout=30)
    pem = certificate(w, cid)
    second = x509.load_pem_x509_certificate(pem.encode())
    assert second.public_key() == first.public_key() and secure(w, "/health", pem, host="127.0.0.2")[0] == 200
    (w.state / "local-tls.pem").write_text("rubbish")
    restart(ENTRY_LINK_LOCAL_BIND="127.0.0.2")
    until(lambda: certificate(w, cid) != pem, "a certificate for a new key", timeout=30)
    assert secure(w, "/health", certificate(w, cid), host="127.0.0.2")[0] == 200


def test_connections_that_go_nowhere_do_not_hold_up_the_intercoms(front):
    w, cid = front, front.cid
    switch(w, cid)
    pem = certificate(w, cid)
    began = time.monotonic()
    silent = socket.create_connection(("127.0.0.1", w.local_port))
    halfway = socket.create_connection(("127.0.0.1", w.local_port))
    halfway.sendall(b"\x16\x03\x01")                                                      # a handshake that never goes on
    rubbish = socket.create_connection(("127.0.0.1", w.local_port))
    rubbish.sendall(b"\x16" + os.urandom(400))
    assert _later(lambda: secure(w, "/health", pem)[0] == 200)
    assert time.monotonic() - began < 15
    old = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    old.check_hostname, old.verify_mode = False, ssl.CERT_NONE
    old.set_ciphers("ALL:@SECLEVEL=0")
    old.minimum_version = old.maximum_version = ssl.TLSVersion.TLSv1_1
    with pytest.raises((ssl.SSLError, ConnectionError)):
        old.wrap_socket(socket.create_connection(("127.0.0.1", w.local_port), timeout=5))
    for s in (silent, halfway, rubbish):
        s.close()
    assert local(w, "/health")[0] == 200                                                  # and plain HTTP on the same port


def _later(check):
    until(lambda: _try(check), "an answer")
    return True


def _try(check):
    try:
        return check()
    except httpx.HTTPError:
        return False

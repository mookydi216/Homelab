"""mqtt_client against a tiny in-process broker (CONNECT, SUBSCRIBE, PUBLISH, PINGREQ)."""
import socket
import struct
import threading
import time

import mqtt_client as mq


class Broker:
    def __init__(self, user=None, password=None):
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(2)
        self.port = self.srv.getsockname()[1]
        self.got, self.subs, self.auth = [], [], None
        self.user, self.password = user, password
        self.conn = None
        threading.Thread(target=self.serve, daemon=True).start()

    def read(self, c):
        first = c.recv(1)
        if not first:
            raise OSError
        mult, n = 1, 0
        while True:
            b = c.recv(1)[0]
            n += (b & 127) * mult
            if not b & 128:
                break
            mult *= 128
        data = b""
        while len(data) < n:
            data += c.recv(n - len(data))
        return first[0], data

    def serve(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.conn = c
            try:
                first, d = self.read(c)
                assert first == 0x10
                flags = d[7]
                p = 10 + 2
                cid_len = struct.unpack(">H", d[10:12])[0]
                p += cid_len
                if flags & 0x80:
                    ul = struct.unpack(">H", d[p:p + 2])[0]
                    user = d[p + 2:p + 2 + ul].decode()
                    p += 2 + ul
                    pl = struct.unpack(">H", d[p:p + 2])[0]
                    pw = d[p + 2:p + 2 + pl].decode()
                    self.auth = (user, pw)
                ok = self.user is None or self.auth == (self.user, self.password)
                c.sendall(bytes([0x20, 2, 0, 0 if ok else 5]))
                if not ok:
                    continue
                while True:
                    first, d = self.read(c)
                    t = first >> 4
                    if t == 8:
                        pid = d[:2]
                        n = struct.unpack(">H", d[2:4])[0]
                        self.subs.append(d[4:4 + n].decode())
                        c.sendall(bytes([0x90, 3]) + pid + b"\x00")
                    elif t == 3:
                        n = struct.unpack(">H", d[:2])[0]
                        self.got.append((d[2:2 + n].decode(), d[2 + n:].decode(), bool(first & 1)))
                    elif t == 12:
                        c.sendall(b"\xd0\x00")
            except (OSError, AssertionError, IndexError):
                pass

    def push(self, topic, payload):
        t = mq.enc_str(topic)
        self.conn.sendall(mq.packet(0x30, t + payload.encode()))


def wait(cond, secs=3):
    end = time.time() + secs
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_topic_match():
    assert mq.topic_match("a/+/c", "a/b/c") and mq.topic_match("a/#", "a/b/c/d") and mq.topic_match("#", "x")
    assert not mq.topic_match("a/+", "a/b/c") and not mq.topic_match("a/b", "a")


def test_publish_subscribe_and_auth():
    b = Broker("u", "p")
    m = mq.Mqtt("127.0.0.1", b.port, "u", "p")
    m.subscribe("home/#")
    m.start()
    assert wait(lambda: m.connected) and b.auth == ("u", "p")
    assert wait(lambda: "home/#" in b.subs)
    m.publish("cmnd/lamp/POWER", "ON", retain=True)
    assert wait(lambda: b.got == [("cmnd/lamp/POWER", "ON", True)])
    b.push("home/lamp/state", "ON")
    assert wait(lambda: m.get("home/+/state") == {"home/lamp/state": "ON"})
    seen = []
    m.listeners.append(lambda t, p: seen.append((t, p)))
    b.push("home/x", "1")
    assert wait(lambda: seen == [("home/x", "1")])
    m.stop()


def test_wrong_password_reports_error():
    b = Broker("u", "p")
    m = mq.Mqtt("127.0.0.1", b.port, "u", "bad")
    m.start()
    assert wait(lambda: "refused" in m.error)
    assert not m.connected
    try:
        m.publish("t", "x")
        assert False
    except OSError as e:
        assert "not connected" in str(e)
    m.stop()

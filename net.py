# Wi-Fi station and a small non-blocking TCP server. No threads.

import json

try:
    import socket
except ImportError:
    import usocket as socket

try:
    import network
except ImportError:
    network = None

WOULD_BLOCK = (11, 35, 115, 119, 10035)
MAX_LINE = 1024
MAX_PENDING = 16384


def _would_block(exc):
    return bool(exc.args) and exc.args[0] in WOULD_BLOCK


def load_wifi(path="wifi.json"):
    """Returns (data, error)."""
    try:
        with open(path) as f:
            data = json.load(f)
    except OSError:
        return None, "no wifi.json: Wi-Fi is off"
    except ValueError:
        return None, "wifi.json is not valid JSON"
    if not isinstance(data, dict) or not data.get("ssid"):
        return None, "wifi.json has no ssid"
    return data, None


class Wifi:
    """Joins the network and tries again when it is lost. Never blocks."""

    RETRY_MS = 30000

    def __init__(self, data, ticks_ms, ticks_diff):
        self._ms = ticks_ms
        self._diff = ticks_diff
        self.data = data
        self.error = None
        self.wlan = None
        self.hostname = "turntable"
        self.was_up = False
        self._since = ticks_ms()
        if data is None:
            return
        if network is None or not hasattr(network, "WLAN"):
            self.error = "this build has no network.WLAN"
            return
        self.hostname = data.get("hostname") or "turntable"
        try:
            if hasattr(network, "hostname"):
                network.hostname(self.hostname)   # also the mDNS name
            else:
                self.error = "no network.hostname: use the IP address"
            self.wlan = network.WLAN(network.STA_IF)
            self.wlan.active(True)
            if hasattr(network.WLAN, "PM_NONE"):
                self.wlan.config(pm=network.WLAN.PM_NONE)
            else:
                self.error = "cannot turn Wi-Fi power save off"
            self._connect()
        except Exception as exc:
            self.error = "Wi-Fi start failed: %r" % (exc,)

    def _connect(self):
        self._since = self._ms()
        try:
            self.wlan.connect(self.data["ssid"], self.data.get("password", ""))
        except OSError as exc:
            self.error = "connect: %r" % (exc,)

    def drop(self):
        """Leave the network. service() joins again after RETRY_MS."""
        self._since = self._ms()
        try:
            self.wlan.disconnect()
        except OSError:
            pass

    def off(self):
        """Radio off until the next restart. False if there is none."""
        if self.wlan is None:
            return False
        wlan, self.wlan = self.wlan, None
        self.error = "switched off until the next restart"
        try:
            wlan.disconnect()
        except Exception:
            pass
        try:
            wlan.active(False)
        except Exception:
            pass
        return True

    def connected(self):
        return self.wlan is not None and self.wlan.isconnected()

    def service(self):
        if self.wlan is None:
            return
        if self.wlan.isconnected():
            self.was_up = True
            self._since = self._ms()
            self.error = None
        elif self._diff(self._ms(), self._since) > self.RETRY_MS:
            try:
                self.wlan.disconnect()
            except OSError:
                pass
            self._connect()

    def status(self):
        out = {"configured": self.data is not None,
               "connected": self.connected(), "hostname": self.hostname}
        if self.data is not None:
            out["ssid"] = self.data.get("ssid")
        if self.connected():
            out["ip"] = self.wlan.ifconfig()[0]
        elif self.wlan is not None:
            out["status"] = self.wlan.status()
        if self.error:
            out["error"] = self.error
        return out


class Client:
    def __init__(self, sock, now_ms, authed):
        self.sock = sock
        self.rx = b""
        self.tx = b""
        self.authed = authed
        self.last_ms = now_ms
        self.closing = False
        self.skip = False      # inside an over long line


class Server:
    """handle(line, t_rx) -> reply dict. now_us() -> board time."""

    def __init__(self, port, handle, now_us, ticks_ms, ticks_diff,
                 token=None, max_clients=3, host="0.0.0.0"):
        self.handle = handle
        self.now_us = now_us
        self._ms = ticks_ms
        self._diff = ticks_diff
        self.token = token or None
        self.max_clients = max_clients
        self.clients = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(socket.getaddrinfo(host, port)[0][-1])
        self.sock.listen(max_clients)
        self.sock.setblocking(False)

    def close(self):
        self.drop_all()
        self.sock.close()

    def drop(self, client):
        try:
            client.sock.close()
        except OSError:
            pass
        if client in self.clients:
            self.clients.remove(client)

    def drop_all(self):
        for client in list(self.clients):
            self.drop(client)

    def queue(self, client, obj):
        client.tx += json.dumps(obj).encode() + b"\n"
        if len(client.tx) > MAX_PENDING:
            self.drop(client)

    def broadcast(self, obj):
        for client in list(self.clients):
            if client.authed:
                self.queue(client, obj)

    def _accept(self):
        try:
            sock = self.sock.accept()[0]
        except OSError:
            return
        sock.setblocking(False)
        now = self._ms()
        if len(self.clients) >= self.max_clients:
            # A PC that vanished must not hold its place for ever.
            oldest = max(self.clients, key=lambda c: self._diff(now, c.last_ms))
            if self._diff(now, oldest.last_ms) > 60000:
                self.drop(oldest)
            else:
                try:
                    sock.send(b'{"ok":false,"error":"too many clients"}\n')
                except OSError:
                    pass
                sock.close()
                return
        self.clients.append(Client(sock, now, self.token is None))

    def _line(self, client, line):
        t_rx = self.now_us()
        if not client.authed:
            try:
                message = json.loads(line)
                good = (message.get("cmd") == "auth"
                        and message.get("token") == self.token)
            except (ValueError, AttributeError):
                good = False
            if good:
                client.authed = True
                self.queue(client, {"ok": True, "cmd": "auth"})
            else:
                self.queue(client, {"ok": False, "error": "send auth with the token first"})
                client.closing = True
            return
        self.queue(client, self.handle(line, t_rx))

    def _read(self, client):
        try:
            data = client.sock.recv(512)
        except OSError as exc:
            if not _would_block(exc):
                self.drop(client)
            return
        if not data:
            self.drop(client)
            return
        client.last_ms = self._ms()
        client.rx += data
        while client in self.clients and not client.closing:
            end = client.rx.find(b"\n")
            if end < 0:
                break
            line = client.rx[:end].strip()
            client.rx = client.rx[end + 1:]
            if client.skip:
                client.skip = False
            elif len(line) > MAX_LINE:
                self.queue(client, {"ok": False, "error": "line too long"})
            elif line:
                self._line(client, line)
        if len(client.rx) > MAX_LINE:
            # Throw the rest of this line away as it arrives.
            if not client.skip:
                self.queue(client, {"ok": False, "error": "line too long"})
                client.skip = True
            client.rx = b""

    def _write(self, client):
        if client.tx:
            try:
                sent = client.sock.send(client.tx)
            except OSError as exc:
                if not _would_block(exc):
                    self.drop(client)
                return
            if sent:
                client.tx = client.tx[sent:]
        if client.closing and not client.tx:
            self.drop(client)

    def service(self):
        self._accept()
        for client in list(self.clients):
            if not client.closing:
                self._read(client)
            if client in self.clients:
                self._write(client)

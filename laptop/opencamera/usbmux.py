"""Minimal client for Apple's usbmux service, which tunnels TCP over the USB cable."""
import plistlib
import socket
import struct

SERVICE = ("127.0.0.1", 27015)


def _open() -> socket.socket:
    s = socket.create_connection(SERVICE, timeout=5)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    return s


def _recv(s: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        part = s.recv(n - len(data))
        if not part:
            raise ConnectionError("usbmux closed the connection")
        data += part
    return data


def _request(s: socket.socket, message: str, **extra) -> dict:
    body = plistlib.dumps({"MessageType": message, "ClientVersionString": "OpenCamera",
                           "ProgName": "OpenCamera", **extra})
    s.sendall(struct.pack("<IIII", 16 + len(body), 1, 8, 1) + body)
    length = struct.unpack("<IIII", _recv(s, 16))[0]
    if not 16 <= length <= 4 << 20:
        raise ConnectionError("Bad usbmux reply")
    return plistlib.loads(_recv(s, length - 16))


def list_usb_devices() -> list[int]:
    with _open() as s:
        devices = _request(s, "ListDevices").get("DeviceList", [])
    return [d["DeviceID"] for d in devices if d.get("Properties", {}).get("ConnectionType") == "USB"]


def connect(device_id: int, port: int) -> socket.socket | None:
    """A socket tunnelled to a port on the device, or None if nothing listens there."""
    s = _open()
    try:
        if _request(s, "Connect", DeviceID=device_id, PortNumber=socket.htons(port)).get("Number") == 0:
            return s
    except BaseException:
        s.close()
        raise
    s.close()
    return None

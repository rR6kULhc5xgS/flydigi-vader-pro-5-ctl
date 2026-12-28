"""Runs the CLI against a simulated controller through both backends.

The Windows run replaces the DLL calls, so it checks buffer sizes, report id
handling, overlapped I/O bookkeeping and struct layout -- not Windows itself.
"""
import contextlib, ctypes, io, os, socket, sys, tempfile, threading, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from flydigi import cli, device, transport, transport_windows as W


class Sim:
    """Answers on-wire reports (no report id) like the controller."""
    def __init__(self): self.third = 0; self.ignore = False; self.active = 1

    def handle(self, wire):
        assert wire[:2] == b"\x5a\xa5", wire
        cmd, n = wire[2], wire[3]
        assert wire[2 + n] == sum(wire[2:2 + n]) & 0xFF
        if self.ignore: return []
        body = bytearray(32); body[:5] = bytes((0x5A, 0xA5, cmd, 1, 0))
        if cmd == 0x11:
            if wire[8] != 0xFF: self.third = wire[8]
        elif cmd == 0x10: body[5] = 1; body[9] = self.third
        elif cmd == 0x01: body[5] = 130; body[15:17] = b"\x71\x54"
        elif cmd == 0xA1: body[5] = self.active
        elif cmd in (0xA2, 0xA3, 0xA7, 0xAC): self.active = body[5] = wire[4]  # reads select too
        body[31] = sum(body[2:31]) & 0xFF
        noise = bytes.fromhex("5aa5ef") + bytes(29)     # live input report
        return [noise, bytes(body)]


class FakeWin:
    PATHS = {r"\\?\hid#pad": (0x37D7, 0x2401, 0x01), r"\\?\hid#ctl": (0x37D7, 0x2401, 0xFFA0),
             r"\\?\hid#wired": (0x37D7, 0x2401, 0xFFEF), r"\\?\hid#mouse": (0x046D, 1, 1)}

    def __init__(self, sim, deny=False):
        self.sim, self.deny, self.err = sim, deny, 0
        self.handles, self.next, self.queue, self.reading, self.cancelled = {}, 100, [], None, False

    # kernel32
    def CreateFileW(self, path, access, *_):
        if self.deny and access: self.err = 5; return W.INVALID_HANDLE
        self.next += 1; self.handles[self.next] = path; return self.next
    def CreateEventW(self, *_): self.next += 1; self.handles[self.next] = "ev"; return self.next
    def ResetEvent(self, h): return 1
    def CloseHandle(self, h):
        assert self.reading is None, "closed during pending read"
        del self.handles[h]; return 1
    def WriteFile(self, h, buf, n, done, ov):
        assert n == 33 and buf.raw[0] == 0, (n, buf.raw)
        self.queue += self.sim.handle(buf.raw[1:33]); self.err = 997; return 0
    def ReadFile(self, h, buf, n, done, ov):
        assert self.reading is None and n == 33
        self.reading = (buf, ov._obj); self.err = 997; return 0
    def WaitForSingleObject(self, ev, ms):
        if self.reading and ev == self.reading[1].hEvent:
            return 0 if self.queue else 258
        return 0
    def GetOverlappedResult(self, h, ov, done, wait):
        if self.reading and ov._obj is self.reading[1]:
            buf = self.reading[0]; self.reading = None
            if self.cancelled: self.cancelled = False; self.err = 995; return 0
            ctypes.memmove(buf, b"\0" + self.queue.pop(0), 33)
        done._obj.value = 33; return 1
    def CancelIoEx(self, h, ov): self.cancelled = True; return 1

    # setupapi
    def SetupDiGetClassDevsW(self, *_): return 7
    def SetupDiDestroyDeviceInfoList(self, h): return 1
    def SetupDiEnumDeviceInterfaces(self, h, n, g, i, d):
        assert d._obj.cbSize == 32
        d._obj.Flags = i; return int(i < len(self.PATHS))
    def SetupDiGetDeviceInterfaceDetailW(self, h, d, buf, n, need, x):
        raw = (list(self.PATHS)[d._obj.Flags] + "\0").encode("utf-16-le")
        if buf is None: need._obj.value = 4 + len(raw); return 0
        assert buf.raw[:4] == b"\x08\0\0\0"
        ctypes.memmove(ctypes.addressof(buf) + 4, raw, len(raw)); return 1

    # hid
    def HidD_GetHidGuid(self, g): pass
    def HidD_GetAttributes(self, h, a):
        a._obj.VendorID, a._obj.ProductID, _ = self.PATHS[self.handles[h]]; return 1
    def HidD_GetProductString(self, h, b, n): return 0
    def HidD_GetPreparsedData(self, h, p): p._obj.value = h; return 1
    def HidD_FreePreparsedData(self, p): return 1
    def HidP_GetCaps(self, p, c):
        c._obj.UsagePage = self.PATHS[self.handles[p.value]][2]
        c._obj.InputReportByteLength = c._obj.OutputReportByteLength = 33
        return 0x00110000


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue() + err.getvalue()


class Windows(unittest.TestCase):
    def go(self, fake, *argv):
        with mock.patch.object(sys, "platform", "win32"), \
             mock.patch.object(W, "_dlls", (fake,) * 3), \
             mock.patch.object(ctypes, "get_last_error", lambda: fake.err, create=True), \
             mock.patch.object(ctypes, "FormatError", str, create=True):
            r = run(*argv)
        self.assertEqual(fake.handles, {}, "leaked handles")
        return r

    def test_layout(self):
        self.assertEqual([ctypes.sizeof(t) for t in (W.GUID, W.SP_DEVICE_INTERFACE_DATA,
            W.HIDD_ATTRIBUTES, W.HIDP_CAPS, W.OVERLAPPED)], [16, 32, 12, 64, 32])

    def test_commands(self):
        f = FakeWin(Sim())
        self.assertIn("control", self.go(f, "list")[1])
        self.assertIn("7.1.5.4", self.go(f, "info")[1])
        self.assertEqual(self.go(f, "third-party"), (0, "off\n"))
        self.assertEqual(self.go(f, "third-party", "on")[0], 0)
        self.assertEqual(self.go(f, "third-party"), (0, "on\n"))
        self.assertEqual(self.go(f, "third-party", "off")[0], 0)
        self.assertEqual(f.sim.third, 0)
        self.assertEqual(self.go(f, "status")[0], 0)

    def test_backup_keeps_active_profile(self):
        f = FakeWin(Sim())
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(self.go(f, "backup", d)[0], 0)
            self.assertIn("profile3.led.bin", os.listdir(d))
        self.assertEqual(f.sim.active, 1)

    def test_failures(self):
        code, text = self.go(FakeWin(Sim(), deny=True), "info")
        self.assertEqual(code, 1); self.assertIn("Close Space Station", text)
        s = Sim(); s.ignore = True
        code, text = self.go(FakeWin(s), "info")
        self.assertEqual(code, 1); self.assertIn("No reply", text)
        f = FakeWin(Sim()); f.PATHS = {}
        self.assertEqual(self.go(f, "info")[0], 2)


@unittest.skipIf(sys.platform == "win32", "hidraw I/O needs a POSIX system")
class Linux(unittest.TestCase):
    def test_commands(self):
        sim = Sim()
        def fake_open(path, flags):
            a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            def serve():
                with b:
                    while d := b.recv(64):
                        assert d[0] == 0
                        for r in sim.handle(d[1:] + b"\0"): b.send(r)
            threading.Thread(target=serve, daemon=True).start()
            return a.detach()
        ifaces = [device.HidInterface("/dev/hidraw3", 0x37D7, 0x2401, 0xFFA0)]
        with mock.patch.object(device, "enumerate_interfaces", lambda: ifaces), \
             mock.patch.object(transport.os, "open", fake_open):
            self.assertIn("7.1.5.4", run("info")[1])
            self.assertEqual(run("third-party", "on")[0], 0)
            self.assertEqual(run("third-party"), (0, "on\n"))


if __name__ == "__main__":
    unittest.main()

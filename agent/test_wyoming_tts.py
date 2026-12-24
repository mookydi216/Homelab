import json
import threading
import wave
import io
import socketserver

import wyoming_tts as wt


def test_synthesize_reads_audio_events():
    pcm = b"\x01\x00" * 100

    class H(socketserver.StreamRequestHandler):
        def handle(self):
            req = json.loads(self.rfile.readline())
            assert req["type"] == "synthesize" and req["data"]["text"] == "ola mundo" and req["data"]["voice"]["name"] == "v1"
            ev = lambda t, d=None, p=b"": self.wfile.write((json.dumps({"type": t, "data": d or {}, "payload_length": len(p)}) + "\n").encode() + p)
            ev("audio-start", {"rate": 16000, "width": 2, "channels": 1})
            ev("audio-chunk", {"rate": 16000, "width": 2, "channels": 1}, pcm)
            ev("audio-stop")

    srv = socketserver.TCPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    wav = wt.synthesize("ola   mundo", "127.0.0.1", srv.server_address[1], voice="v1", timeout=5)
    with wave.open(io.BytesIO(wav)) as w:
        assert (w.getframerate(), w.getnframes()) == (16000, 100)
    srv.server_close()

import socketserver
import threading
import mailer
import importlib.util
from pathlib import Path


import pytest

@pytest.mark.parametrize("drop", [False, True])
def test_smtp_loopback_wire(monkeypatch, drop):
    spec = importlib.util.spec_from_file_location("mailer_wire_real", Path(mailer.__file__))
    real = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(real)
    received=[]
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.wfile.write(b'220 localhost test\r\n')
            while True:
                line=self.rfile.readline()
                if not line: return
                cmd=line.split()[0].upper()
                if cmd==b'DATA':
                    self.wfile.write(b'354 continue\r\n'); chunks=[]
                    while True:
                        part=self.rfile.readline()
                        if part in (b'.\r\n',b''): break
                        chunks.append(part)
                    received.append(b''.join(chunks))
                    if drop: return
                    reply=b'250 accepted\r\n'
                elif cmd==b'QUIT':
                    self.wfile.write(b'221 bye\r\n'); return
                else: reply=b'250 OK\r\n'
                self.wfile.write(reply)
    with socketserver.TCPServer(('127.0.0.1',0),Handler) as server:
        thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
        try:
            for k,v in {'SMTP_HOST':'127.0.0.1','SMTP_PORT':str(server.server_address[1]),'SMTP_SECURITY':'none','SMTP_USER':'','MAIL_FROM':'sender@example.com'}.items(): monkeypatch.setenv(k,v)
            from contextlib import nullcontext
            with pytest.raises(real.DeliveryUncertain) if drop else nullcontext():
                real.send_smtp('recipient@example.com','Wire probe','Synthetic message',key='wire-test')
            assert len(received)==1 and b'Synthetic message' in received[0] and b'Message-ID: <ats-' in received[0]
        finally: server.shutdown(); thread.join()

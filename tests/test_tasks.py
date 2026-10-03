from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from club.cli import parser
from club.config import Options, load_options
from club.tasks import CETask, CETaskPool, RequestLimiter
from club.session import ClubClient


class LimiterTests(unittest.TestCase):
    def test_shared_cap_and_start_spacing_with_jitter(self):
        limiter = RequestLimiter(2, .02, .02)
        starts, active, peak = [], 0, 0
        lock = threading.Lock()
        def work():
            nonlocal active, peak
            with limiter.slot():
                with lock:
                    starts.append(time.monotonic())
                    active += 1
                    peak = max(peak, active)
                time.sleep(.09)
                with lock:
                    active -= 1
        with patch('club.tasks.random.random', return_value=.5):
            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(lambda _: work(), range(6)))
        self.assertEqual(peak, 2)
        self.assertTrue(all(b-a >= .028 for a,b in zip(starts,starts[1:])), starts)

    def test_exception_releases_slot_and_reconfigure(self):
        limiter = RequestLimiter(1, 0, 0)
        with self.assertRaises(RuntimeError):
            with limiter.slot():
                raise RuntimeError()
        limiter.configure(maxrequests=2, delay=.01, jitter=.01)
        with limiter.slot():
            self.assertEqual(limiter.maxrequests, 2)
        for values in [(0,0,0), (1,-1,0), (1,0,float('nan')), (True,0,0), (2.5,0,0)]:
            with self.assertRaises(ValueError):
                RequestLimiter(*values)

    def test_cli_config_limits(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'config.yaml'
            p.write_text('maxrequests: 3\ndelay: 0.1\njitter: 0.2\n')
            opts=load_options(parser().parse_args(['--config',str(p),'check','--delay','0.05']))
            self.assertEqual((opts.maxrequests,opts.delay,opts.jitter),(3,.05,.2))
            for text in ['delay: .nan', 'maxrequests: 1.5', 'maxrequests: true', 'jitter: -1']:
                p.write_text(text)
                with self.assertRaises(ValueError):
                    load_options(parser().parse_args(['--config',str(p),'check']))


class PoolTests(unittest.TestCase):
    def test_futures_results_exceptions_and_worker_sessions(self):
        barrier=threading.Barrier(3)
        with CETaskPool(Options(maxrequests=3,delay=0,jitter=0)) as pool:
            def identify(client):
                barrier.wait(timeout=5)
                return id(client.session), id(client.limiter)
            futures=[pool.submit(CETask('identify',identify)) for _ in range(3)]
            results=[f.result(timeout=5) for f in futures]
            self.assertEqual(len({x[0] for x in results}),3)
            self.assertEqual(len({x[1] for x in results}),1)
            def fail(client):
                raise ValueError('task failed')
            with self.assertRaisesRegex(ValueError,'task failed'):
                pool.submit(fail).result(timeout=5)

    def test_http_redirects_and_body_downloads_obey_cap(self):
        lock=threading.Lock()
        state={'active':0,'peak':0,'starts':[]}
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_GET(self):
                with lock:
                    state['active']+=1
                    state['peak']=max(state['peak'],state['active'])
                    state['starts'].append(time.monotonic())
                if self.path=='/redirect':
                    self.send_response(302)
                    self.send_header('Location','/body')
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header('Content-Length','2')
                    self.end_headers()
                    time.sleep(.04)
                    self.wfile.write(b'ok')
                with lock:state['active']-=1
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        t=threading.Thread(target=server.serve_forever,daemon=True);t.start()
        try:
            with CETaskPool(Options(maxrequests=1,delay=.01,jitter=0),workers=4) as pool:
                futures=[pool.submit(lambda c:c.session.get(f'http://127.0.0.1:{server.server_port}/redirect',timeout=3).text) for _ in range(4)]
                self.assertEqual([f.result(timeout=5) for f in futures],['ok']*4)
            self.assertEqual(len(state['starts']),8)
            self.assertEqual(state['peak'],1)
            # Server-thread scheduling can bunch arrival timestamps even when
            # client starts are spaced correctly; spacing is tested at the limiter
            # in test_shared_cap_and_start_spacing_with_jitter.
        finally:
            server.shutdown();server.server_close();t.join()

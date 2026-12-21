import base64
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread

import pytest

from projects.incident_summaries.diagnostic_archive import ArchivingDiagnosticClient, correct_case_overlaps
from projects.incident_summaries.diagnostic_cases import iter_cases


def test_archive_preserves_response_bytes_and_rejects_modified_evidence(tmp_path):
    body = b'{ "choices": [{"message": {"content": "{\\"a\\":\\"low\\",\\"c\\":\\"CLRP\\"}"}}] }\n'
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(self.rfile.read(int(self.headers['Content-Length'])))
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = ArchivingDiagnosticClient(f'http://127.0.0.1:{server.server_port}/v1', 'demo',
                                               archive_dir=tmp_path)
            case = next(iter_cases('dev'))
            result = client.complete_case(case)
            assert result.candidate == {'a': 'low', 'c': 'CLRP'}
            path = tmp_path / f'{case.case_id}.json'
            capture = json.loads(path.read_text())
            assert base64.b64decode(capture['http']['body_base64']) == body
            assert capture['http']['body_sha256'] == sha256(body).hexdigest()
            assert capture['request_sha256'] == sha256(requests[0]).hexdigest()
            assert client.complete_case(case) == result and len(requests) == 1
            capture['http']['body_base64'] = base64.b64encode(b'corrupted').decode()
            path.write_text(json.dumps(capture))
            with pytest.raises(ValueError, match='integrity check'):
                client.complete_case(case)
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_overlap_compares_ids_and_does_not_assume_equal_totals_overlap():
    def row(case_id, correct_methods):
        return {'id': case_id, 'methods': {
            method: {'assessment_correct': method in correct_methods}
            for method in ('original_transport_rules', 'small')
        }}

    report = {'cases': [row('heldout-01', ('original_transport_rules',)), row('heldout-02', ('small',))]}
    overlap = correct_case_overlaps(report)
    assert overlap['correct_case_ids'] == {'original_transport_rules': ['heldout-01'], 'small': ['heldout-02']}
    assert overlap['also_correct_by_timing_rules']['small'] == []

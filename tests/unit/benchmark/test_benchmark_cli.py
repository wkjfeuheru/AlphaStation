import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))


def test_cli_help_and_report_do_not_need_network_or_credentials(tmp_path):
    entry = ROOT / 'scripts/measure/measure_harness.py'
    assert entry.exists(), 'benchmark CLI is not implemented'
    result = subprocess.run([sys.executable, str(entry), '--help'], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0
    result = subprocess.run([sys.executable, str(entry), 'report', '--output', str(tmp_path)], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode != 0
    assert not (tmp_path / 'experiment.sqlite').exists()


def test_capture_reuses_verified_receipts_and_rejects_changed_requests(tmp_path):
    assert importlib.util.find_spec('benchmarks.harness.capture') is not None, 'capture is not implemented'
    from benchmarks.harness.capture import collect
    class Client:
        def list_tools(self):
            return [{'name': 'select_astock', 'inputSchema': {'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query'], 'additionalProperties': False}}]
        def call_tool(self, name, arguments):
            return {'datas': [{'revenue': 10}]}
    requests = [{'id': 'annual', 'tool': 'select_astock', 'arguments': {'query': '2025年营收'}}]
    first = collect(Client(), requests, tmp_path)
    class Disconnected(Client):
        def call_tool(self, *args):
            raise AssertionError('committed source request must not be repeated')
    assert collect(Disconnected(), requests, tmp_path) == first
    requests[0]['arguments']['query'] = 'different'
    with pytest.raises(ValueError):
        collect(Client(), requests, tmp_path)


def test_unmapped_sources_are_not_silently_frozen(tmp_path):
    assert importlib.util.find_spec('benchmarks.harness.capture') is not None, 'capture is not implemented'
    from benchmarks.harness.capture import bind_sources
    with pytest.raises(ValueError):
        bind_sources({'raw:a': {'raw': {'x': 1}}}, {'records': {}, 'bindings': {}})


def test_report_does_not_label_unverified_journal_as_real_model_results(tmp_path):
    from benchmarks.harness.ledger import ExperimentLedger
    from benchmarks.harness.report import generate
    book = ExperimentLedger(tmp_path / 'experiment.sqlite', cap='30', input_price='1', output_price='1')
    book.start('r', {'task': 'T1', 'mode': 'direct', 'repeat': 1})
    book.finish('r', {'success': False, 'failure': 'harness_error', 'elapsed_ms': 10})
    assert generate(tmp_path)['scope'] == 'unverified'
    assert '未验证来源' in (tmp_path / 'report.md').read_text(encoding='utf-8')


def test_explicit_raw_date_and_unit_mapping():
    from benchmarks.harness.dataset import binding_value
    sources = {'raw:a': {'raw': {'day': '20261209', 'amount': '1,234.5'}}}
    assert binding_value(sources, {'source': 'raw:a', 'pointer': '/day', 'date_format': '%Y%m%d'}) == '2026-12-09'
    assert binding_value(sources, {'source': 'raw:a', 'pointer': '/amount', 'numeric': True, 'scale': '10000'}) == 12345000

import pytest

from benchmarks.harness.ledger import ExperimentLedger
from benchmarks.harness.report import generate


@pytest.mark.parametrize('configured,expected', [(None, 4), (10, 10)])
def test_report_uses_frozen_concurrency_not_current_runtime(tmp_path, configured, expected):
    book = ExperimentLedger(tmp_path / 'experiment.sqlite', cap=None, input_price=None, output_price=None)
    config = {'scope': 'real_model_frozen_data', 'price_days': 40}
    if configured is not None:
        config['ptc_max_inflight'] = configured
    book.bind(config)
    result = generate(tmp_path)
    assert result['ptc_max_inflight'] == expected
    assert f'最多 {expected} 路并发' in (tmp_path / 'report.md').read_text(encoding='utf-8')

import sys
from pathlib import Path
from benchmarks.execution import campaign, pilot
from benchmarks.harness.runtime import require_isolated_environment

require_isolated_environment()
ids = ('A01', 'C01', 'D01', 'D02', 'E01', 'J01')
all_tasks = pilot.schedule()
selected = [t for t in all_tasks if t['id'] in ids]
if (tuple(t['id'] for t in selected) != ids
    or any(t['slot'] != 'independent_synthetic' for t in selected)
    or campaign.checksum(campaign.fixture()) != 'b04084795bcc20bf8d00ae4829864b3754c2dc5cba7d0ddcc1d7eefb2b5dc851'
    or not campaign.checksum(campaign.contracts(all_tasks)).startswith('845343cf9f6d')
    or not campaign.checksum(campaign.UNITS).startswith('091d1d724756')
    or not campaign.checksum(campaign.definitions()).startswith('64ba42a98d27')
    or campaign.PROFILE != dict(model='deepseek-flash', thinking='enabled', reasoning_effort='high', max_output_tokens=4096)
    or campaign.CALIBRATED != 'deepseek_flash_high_bytes_div3_v1'):
    raise ValueError('campaign drift')
print(ids, campaign.checksum(selected), campaign.checksum(campaign.contracts(selected)))
if sys.argv[1:] == ['--run-six']:
    campaign.schedule = lambda: selected
    raise SystemExit(campaign.execute(Path('/results'), sys.stdin.readline().strip()))


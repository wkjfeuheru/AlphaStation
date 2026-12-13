"""Prove the lease regression test catches a removed token comparison.

Only the in-process function is replaced; repository files remain untouched.
"""
import inspect
import os
import pytest
from finance_multiagent.application.research import root_state as root_execution

assert os.getenv('FMA_S1_TEST') == '1'
original = root_execution.guard
source = inspect.getsource(original)
mutant = source.replace("run.lease_token != identity['lease_token']", 'False')
assert source != mutant
namespace = vars(root_execution).copy()
exec(compile(mutant, '<lease-mutation>', 'exec'), namespace)
root_execution.guard = namespace['guard']
try:
    code = pytest.main(['tests/integration/harness/test_root_execution.py', '-q', '-k',
                        'concurrent_claim_fences_stale_commit', '--tb=short', '-p', 'no:cacheprovider'])
finally:
    root_execution.guard = original
if code != pytest.ExitCode.TESTS_FAILED:
    raise RuntimeError(f'Lease mutation was not detected: exit={code}')
print('Expected mutation failure detected; original function restored; repository unchanged.')

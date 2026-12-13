"""Historical research/lease/evidence fixture plus object-hash migration validation."""
import hashlib
import json
import os
from io import BytesIO
from uuid import uuid4
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from finance_multiagent.infrastructure.persistence.session import database_url
from finance_multiagent.infrastructure.storage.objects import object_store
from finance_multiagent.infrastructure.storage.objects import bucket_name
from verify_s1_migration import main as verify


def main():
    assert os.getenv('FMA_S1_TEST') == '1' and os.environ['POSTGRES_DB'].startswith('fixture_')
    command.upgrade(Config('alembic.ini'), '0006_turn_leases')
    engine = create_engine(database_url())
    user, ws, thread, turn = [uuid4() for _ in range(4)]
    content = b'S1 retained fixture evidence: value=12; period=2026-12-01.'
    sha = hashlib.sha256(content).hexdigest()
    key = f'migration-fixture/{ws.hex}.txt'
    store = object_store()
    bucket = bucket_name()
    if not store.bucket_exists(bucket):
        store.make_bucket(bucket)
    store.put_object(bucket, key, BytesIO(content), len(content))
    with engine.begin() as db:
        db.execute(text("INSERT INTO users(id,email,display_name,password_hash) VALUES (:u,'fixture@test.invalid','fixture','unused')"), {'u': user})
        db.execute(text("INSERT INTO workspaces(id,name,owner_id) VALUES (:w,'migration fixture',:u)"), {'w': ws, 'u': user})
        db.execute(text("INSERT INTO threads(id,workspace_id,created_by) VALUES (:t,:w,'fixture')"), {'t': thread, 'w': ws})
        db.execute(text("INSERT INTO turns(id,workspace_id,thread_id,seq,input_json,status) VALUES (:t,:w,:th,1,'{}','succeeded')"), {'t': turn, 'w': ws, 'th': thread})
        db.execute(text("""INSERT INTO files(id,workspace_id,path,name,storage_uri,sha256,size_bytes)
            VALUES (:id,:w,'fixture.txt','fixture.txt',:uri,:sha,:size)"""),
            {'id': uuid4(), 'w': ws, 'uri': f's3://{bucket}/{key}', 'sha': sha, 'size': len(content)})
        for status in ('succeeded', 'failed', 'waiting', 'running'):
            plan, task, run, artifact = [uuid4() for _ in range(4)]
            db.execute(text("""INSERT INTO plans(id,workspace_id,origin_thread_id,source,mode_rationale,status,
                waiting_reason,inputs,completion_policy,created_by) VALUES
                (:p,:w,:th,'direct','historical fixture',:status,:reason,'{}','{"mode":"all_tasks"}','fixture')"""),
                {'p': plan, 'w': ws, 'th': thread, 'status': status, 'reason': 'needs_attention' if status == 'waiting' else None})
            db.execute(text("""INSERT INTO tasks(id,workspace_id,plan_id,task_key,kind,profile,status,current_task_run_id)
                VALUES (:t,:w,:p,'research','agent','leader',:status,:r)"""),
                {'t': task, 'w': ws, 'p': plan, 'status': status.upper(), 'r': run})
            db.execute(text("""INSERT INTO task_runs(id,workspace_id,task_id,attempt,status,input_fingerprint,
                lease_expires_at,checkpoint_id,output_ports) VALUES
                (:r,:w,:t,1,:status,'fixture-input',now()+interval '1 hour','historical-checkpoint',:ports)"""),
                {'r': run, 'w': ws, 't': task, 'status': status, 'ports': json.dumps({'summary': status + ' fixture'})})
            db.execute(text("""INSERT INTO artifacts(id,workspace_id,plan_id,task_id,task_run_id,kind,logical_id,
                version,storage_uri,sha256,size_bytes,created_by) VALUES
                (:a,:w,:p,:t,:r,'file',:logical,1,:uri,:sha,:size,'fixture')"""),
                {'a': artifact, 'w': ws, 'p': plan, 't': task, 'r': run, 'logical': str(artifact),
                 'uri': f's3://{bucket}/{key}', 'sha': sha, 'size': len(content)})
            db.execute(text("""INSERT INTO provenance_records(id,workspace_id,turn_id,plan_id,task_run_id,
                agent,source,result_hash,raw_result,result_artifact_ref,status) VALUES
                (:id,:w,:tu,:p,:r,'leader','fixture',:sha,:raw,:ref,'ok')"""),
                {'id': uuid4(), 'w': ws, 'tu': turn, 'p': plan, 'r': run, 'sha': sha, 'raw': None,
                 'ref': json.dumps({'artifact_id': 'art_' + artifact.hex, 'version': 1, 'content_hash': 'sha256:' + sha})})
            db.execute(text("""INSERT INTO plan_events(id,workspace_id,plan_id,seq,type,payload)
                VALUES (:id,:w,:p,1,'plan.created','{}')"""), {'id': uuid4(), 'w': ws, 'p': plan})
    report = verify(emit=False)
    with engine.connect() as db:
        assert db.scalar(text('SELECT count(*) FROM plans')) == 4
        assert db.scalar(text('SELECT count(*) FROM plan_runs')) == 0
        assert db.scalar(text('SELECT count(*) FROM tasks t JOIN task_runs r ON r.id=t.current_task_run_id')) == 4
        rows = list(db.execute(text('SELECT storage_uri,sha256 FROM artifacts UNION ALL SELECT storage_uri,sha256 FROM files')))
    for uri, expected in rows:
        b, k = uri.removeprefix('s3://').split('/', 1)
        response = store.get_object(b, k)
        try:
            assert hashlib.sha256(response.read()).hexdigest() == expected
        finally:
            response.close()
            response.release_conn()
    report.update(object_references_verified=len(rows), historical_tasks_retained=4,
                  inflight_replayed=False, synthetic_plan_runs_created=0)
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()

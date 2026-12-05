"""Archive one learner's run before returning that same login to lesson one."""
import json
import uuid


def restart_learning(connect, learner_id, tables, *, clear_current=True):
    archive_id = str(uuid.uuid4())
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS course_restarts (id TEXT PRIMARY KEY, learner_id TEXT NOT NULL REFERENCES learners(id), snapshot TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
        snapshot = {table: [dict(row) for row in db.execute(f"SELECT * FROM {table} WHERE {owned}", (learner_id,))] for table, owned in tables}
        db.execute("INSERT INTO course_restarts(id,learner_id,snapshot) VALUES (?,?,?)", (archive_id, learner_id, json.dumps(snapshot)))
        if clear_current:
            db.execute("UPDATE learners SET current_attempt=NULL WHERE id=?", (learner_id,))
        for table, owned in tables:
            db.execute(f"DELETE FROM {table} WHERE {owned}", (learner_id,))
    return archive_id, snapshot

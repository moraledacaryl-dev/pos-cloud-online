import json

from fastapi.testclient import TestClient


def test_restart_is_confirmed_private_and_keeps_the_same_sign_in(training):
    app,client,root=training
    profile={"name":"Restart cashier","role":"cashier","pin":"392841"}
    assert client.post('/api/training/enrol',json=profile).status_code==200
    person=client.get('/api/training/me').json()['learner']
    from training.curriculum import LESSONS
    lesson=next(row for row in LESSONS if 'cashier' in row['roles'] and row['kind']!='read')
    first=client.post('/api/training/start',json={'lesson':lesson['id'],'mode':'guided'}).json()
    app.state.store.execute("UPDATE attempts SET status='passed',note='Archived practice' WHERE id=?",(first['id'],))
    other=TestClient(app,headers=dict(client.headers))
    other.post('/api/training/enrol',json={**profile,'name':'Other cashier'})
    other.post('/api/training/start',json={'lesson':lesson['id'],'mode':'guided'})
    untouched=other.get('/api/training/me').json()
    assert client.post('/api/training/restart',json={'confirmation':'no'}).status_code==422
    assert client.get('/api/training/me').json()['history']
    result=client.post('/api/training/restart',json={'confirmation':'RESTART'})
    assert result.status_code==200,result.text
    after=client.get('/api/training/me').json()
    assert after['learner']['id']==person['id'] and after['history']==[] and after['completed']==[] and after['attempt'] is None
    assert other.get('/api/training/me').json()['history']==untouched['history']
    snapshot=json.loads(app.state.store.one('SELECT snapshot FROM course_restarts WHERE id=?',(result.json()['archive_id'],))['snapshot'])
    assert snapshot['attempts'][0]['note']=='Archived practice'
    assert client.post('/api/training/resume',json={'id':first['id']}).status_code==404
    client.post('/api/training/sign-out')
    assert client.post('/api/training/sign-in',json={'name':profile['name'],'pin':profile['pin']}).status_code==200
    assert client.get('/api/training/me').json()['learner']['id']==person['id']
    assert client.post('/api/training/start',json={'lesson':lesson['id'],'mode':'independent'}).status_code==409
    fresh=client.post('/api/training/start',json={'lesson':lesson['id'],'mode':'guided'})
    assert fresh.status_code==200 and fresh.json()['id']!=first['id']
    assert TestClient(app,headers=dict(client.headers)).post('/api/training/restart',json={'confirmation':'RESTART'}).status_code==401

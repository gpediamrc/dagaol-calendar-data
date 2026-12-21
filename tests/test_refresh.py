import datetime as dt, hashlib, json, pathlib, tempfile, unittest
import sys
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import refresh as r
CFG=dict(id='england-2026-27',name='Test league',category='스포츠',kind='football',clubs=2,code='en.1',timezone='Europe/London',start=2026,source='https://example.test',license='CC0-1.0',terms='https://example.test/license',approved=True,color='#538BCB')
def fixture(year,time='18:00',state='',teams=('A','B')):
    a,b=teams
    return json.dumps({'matches':[dict(team1=a,team2=b,date=f'{year}-08-01',time=time,status=state),dict(team1=b,team2=a,date=f'{year+1}-05-01',time='19:00')]}).encode()
def mock(next_feed=None,current=None):
    def fetch(url,*args):
        if '/2026-27/' in url:return current or fixture(2026)
        if '/2027-28/' in url and next_feed is not None:return next_feed
        raise OSError('missing')
    return fetch
class Pipeline(unittest.TestCase):
    def test_ucl_complete_phase_and_identity(self):
        cfg={**CFG,'id':'uefa-champions-league','kind':'openligadb','code':'ucl','teamLabels':{'1':'레알'}}
        rows=[]
        roster=list(range(1,37))
        for rnd in range(1,9):
            for pair in range(18):
                a=roster[pair]; b=roster[-1-pair]
                rows.append(dict(leagueShortcut='ucl',leagueSeason=2026,matchID=100*rnd+pair,
                    team1=dict(teamId=a,teamName=f'Team {a}',teamIconUrl='never-publish'),
                    team2=dict(teamId=b,teamName=f'Team {b}'),group=dict(groupOrderID=rnd),
                    matchDateTimeUTC='2026-09-08T20:00:00Z',matchResults=[{'no':'scores'}]))
            roster=[roster[0],roster[-1],*roster[1:-1]]
        first=r.openligadb(cfg,2026,json.dumps(rows).encode())
        self.assertEqual(len(first),144)
        self.assertEqual(first[0]['tags'],['team:1','team:36'])
        self.assertIn('레알',first[0]['title'])
        self.assertNotIn('never-publish',str(first))
        self.assertNotIn('matchResults',str(first))
        rows[0]['matchDateTimeUTC']='2026-09-09T20:00:00Z'; rows[0]['status']='postponed'
        moved=r.openligadb(cfg,2026,json.dumps(rows).encode())
        self.assertEqual(first[0]['id'],moved[0]['id'])
        self.assertEqual(moved[0]['status'],'postponed')
        self.assertNotEqual(first[0]['start'],moved[0]['start'])
        rows[0]['status']='cancelled'
        self.assertEqual(r.openligadb(cfg,2026,json.dumps(rows).encode())[0]['status'],'cancelled')
        with self.assertRaises(ValueError):r.openligadb(cfg,2026,json.dumps(rows[:-1]).encode())
        rows[-1]=rows[0]
        with self.assertRaises(ValueError):r.openligadb(cfg,2026,json.dumps(rows).encode())
    def test_generic_selection(self):
        cfg={**CFG,'kind':'json','minCount':1,'choiceLabels':{'practice':'연습'}}
        data=[dict(id='race1',title='Practice',start='2026-12-21T12:00:00Z',
            end='2026-12-21T13:00:00Z',allDay=False,tags=['practice'])]
        item=r.generic(cfg,'2026',json.dumps(data).encode())[0]
        self.assertEqual(item['tags'],['practice'])
        self.assertEqual(item['tagLabels'],{'practice':'연습'})
    def test_advance_and_history(self):
        old=r.football(CFG,2026,fixture(2026))
        merged,good,errors=r.refresh_one(CFG,old,dt.date(2026,12,21),mock(fixture(2027,teams=('A','C'))))
        self.assertEqual(good,['2026-27','2027-28'])
        self.assertEqual(len(merged),4)
        self.assertEqual(len({x['id'] for x in merged}),4)
        self.assertEqual({x['period'] for x in merged},{'2026-27','2027-28'})
        self.assertEqual([x for x in old if x['id']==merged[0]['id']][0],merged[0])
    def test_move_cancel_reinstate(self):
        old=r.football(CFG,2026,fixture(2026)); moved=r.football(CFG,2026,fixture(2026,'20:00','postponed'))
        self.assertEqual(old[0]['id'],moved[0]['id'])
        self.assertNotEqual(old[0]['start'],moved[0]['start'])
        self.assertEqual(moved[0]['status'],'postponed')
        cancelled=r.football(CFG,2026,fixture(2026,'20:00','cancelled'))
        self.assertEqual(r.merge_period(moved,cancelled,'2026-27')[0]['status'],'cancelled')
        self.assertEqual(r.merge_period(cancelled,old,'2026-27')[0]['status'],'active')
    def test_missing_partial_and_duplicates(self):
        old=r.football(CFG,2026,fixture(2026))
        merged,good,errors=r.refresh_one(CFG,old,dt.date(2026,12,21),mock(current=b'{"matches":[]}'))
        self.assertEqual(merged,old); self.assertEqual(good,[])
        with self.assertRaises(ValueError):r.merge_period(old,old[:1],'2026-27')
        with self.assertRaises(ValueError):r.validate(old+old)
    def test_commit_and_rights_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp)
            (root/'providers.json').write_text(json.dumps([CFG,{**CFG,'id':'unapproved','approved':False}]))
            r.publish(root,dt.date(2026,12,21),mock())
            p=root/'public/catalog.json'; catalog=json.loads(p.read_bytes())
            self.assertEqual(len(catalog['entries']),1)
            e=catalog['entries'][0]; self.assertEqual(e['count'],2)
            self.assertEqual(hashlib.sha256((root/'public'/e['path']).read_bytes()).hexdigest(),e['sha256'])
            r.publish(root,dt.date(2026,12,21),mock(current=b'{}'))
            self.assertEqual(json.loads(p.read_bytes()),catalog)
            (root/'providers.json').write_text(json.dumps([{**CFG,'approved':False}]))
            r.publish(root,dt.date(2026,12,21),mock())
            self.assertFalse(json.loads(p.read_bytes())['entries'][0]['active'])
    def test_generic_json_csv_api(self):
        base={**CFG,'minCount':1,'timezone':'Asia/Seoul'}
        datum={'id':'x','title':'Example','start':'2026-12-21','end':'2026-12-22','allDay':True}
        for kind in ('json','api','csv'):
            b=(b'id,title,start,end,allDay\nx,Example,2026-12-21,2026-12-22,true\n' if kind=='csv' else json.dumps([datum]).encode())
            self.assertEqual(r.generic({**base,'kind':kind},'2026',b)[0]['title'],'Example')
    def test_ics(self):
        try:import icalendar
        except ImportError:self.skipTest('install requirements.txt')
        body=b'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:test\r\nDTSTART;VALUE=DATE:20261221\r\nDTEND;VALUE=DATE:20261222\r\nSUMMARY:Test\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n'
        cfg={**CFG,'kind':'ics','minCount':1}
        self.assertTrue(r.generic(cfg,'2026',body)[0]['allDay'])
        with self.assertRaises(ValueError):r.generic(cfg,'2026',body.replace(b'SUMMARY:',b'RRULE:FREQ=DAILY\r\nSUMMARY:'))
if __name__=='__main__':unittest.main()

#!/usr/bin/env python3
"""Authoritative full-period ingestion. No credentials or private data in publish output."""
from __future__ import annotations
import csv, datetime as dt, hashlib, io, json, os, pathlib, re, tempfile, urllib.error, urllib.request
from zoneinfo import ZoneInfo
ROOT = pathlib.Path(__file__).resolve().parent
MAX_BYTES = 16 * 1024 * 1024
CATEGORIES = {'스포츠','시험','교육','공연','천문','공휴일'}
STATUSES = {'active','postponed','cancelled'}
def require(ok, message):
    if not ok: raise ValueError(message)
def json_bytes(obj):
    return (json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',',':'))+'\n').encode()
def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(data); name=f.name
    os.replace(name,path)
def download(url, headers=None):
    require(url.startswith('https://'),'HTTPS required')
    req=urllib.request.Request(url,headers={'User-Agent':'DAGAOL-Calendar-Data/1 (+https://daruapp.kr; support@daruapp.kr)', **(headers or {})})
    with urllib.request.urlopen(req,timeout=35) as r:
        require(r.geturl().startswith('https://'),'HTTPS redirect required')
        body=r.read(MAX_BYTES+1)
        require(len(body)<=MAX_BYTES,'oversize')
        return body
def tag(name):
    # Provider names stable across order/season; explicit aliases may be supplied in config.
    return name.strip()
def status(raw):
    v=str(raw or '').strip().lower()
    if v in {'postponed','suspended'}: return 'postponed'
    if v in {'cancelled','canceled','abandoned'}: return 'cancelled'
    require(v in {'','active','scheduled','confirmed','finished','played','tbd','timed','tentative'}, 'unknown status: '+v)
    return 'active'
def event(uid,title,period,start,end,all_day,zone,tags=(),state='active',details=''):
    require(isinstance(uid,str) and 0 < len(uid) <= 500 and isinstance(title,str) and 0<len(title)<=500,'invalid id/title')
    require(state in STATUSES and len(period)<=40,'invalid status/period')
    require(all(isinstance(t,str) and 0<len(t)<=200 for t in tags),'invalid tags')
    ZoneInfo(zone)
    parse = dt.date.fromisoformat if all_day else lambda v:dt.datetime.fromisoformat(v.replace('Z','+00:00'))
    a,b=parse(start),parse(end)
    require(a<b and (all_day or a.tzinfo is not None and b.tzinfo is not None),'invalid span')
    return dict(id=uid,title=title,period=period,start=start,end=end,allDay=all_day,zone=zone,tags=sorted(set(tags)),status=state,details=details)
def season_key(year):
    return f'{year}-{(year+1)%100:02}'
def football(cfg,year,body):
    period=season_key(year); rows=json.loads(body)['matches']; n=cfg.get('clubsBySeason',{}).get(period,cfg['clubs'])
    require(len(rows)==n*(n-1),'incomplete league')
    teams=set(); ids=set(); out=[]
    zone=ZoneInfo(cfg['timezone'])
    for row in rows:
        home,away=tag(row['team1']),tag(row['team2'])
        aliases=cfg.get('teamAliases',{})
        home,away=aliases.get(home,home),aliases.get(away,away)
        require(home and away and home!=away,'invalid fixture')
        teams.update([home,away])
        # 0.10.35 current-season UID format stays byte-for-byte identical.
        uid=f"{cfg['id']}:{home}:{away}" if year==cfg['start'] else f"{cfg['id']}:{period}:{home}:{away}"
        require(uid not in ids,'duplicate fixture'); ids.add(uid)
        day=dt.date.fromisoformat(row['date']); require(day.year in (year,year+1),'wrong season')
        time=row.get('time'); state=status(row.get('status'))
        if not time:
            start,end=day.isoformat(),(day+dt.timedelta(days=1)).isoformat(); all_day=True
        else:
            a=dt.datetime.combine(day,dt.time.fromisoformat(time),zone).astimezone(dt.timezone.utc)
            start,end=a.isoformat(),(a+dt.timedelta(hours=2)).isoformat(); all_day=False
        out.append(event(uid,f'{home} vs {away}',period,start,end,all_day,cfg['timezone'],[home,away],state,
            'OpenFootball · '+('시각 미정 · 리그 현지 날짜' if all_day else '경기 종료 시각은 시작 후 2시간으로 추정')))
    require(len(teams)==n,'roster size mismatch')
    return out
def holidays(cfg,year,body):
    obj=json.loads(body); require(isinstance(obj,dict) and len(obj)>=12,'incomplete holiday year')
    out=[]
    for key,names in obj.items():
        day=dt.date.fromisoformat(key)
        require(day.year==year and isinstance(names,list) and names and all(isinstance(x,str) and x for x in names),'invalid holiday')
        # One event per public-holiday date, even if multiple official names apply.
        title=' · '.join(dict.fromkeys(names))
        out.append(event('kr-public-holidays:'+key,title,str(year),key,(day+dt.timedelta(days=1)).isoformat(),True,'Asia/Seoul',details='holidays-kr · 관보 월력요항'))
    return out
def openligadb(cfg,year,body):
    """UCL's league phase is 8 x 18, not a double round-robin.
    Accept additional published knockout rounds without assuming unpublished opponents.
    Match and team identifiers are from the provider; icons, scores and rankings never leave this adapter.
    """
    rows=json.loads(body); period=season_key(year)
    require(isinstance(rows,list) and 144<=len(rows)<=189,'incomplete/oversized UCL season')
    league_rounds={i:[] for i in range(1,9)}
    # Each knockout leg must be complete before it can be included.
    expected={9:8,10:8,11:8,12:8,13:4,14:4,15:2,16:2,17:1}
    knockout={}; ids=set(); pairs=set(); out=[]
    aliases=cfg.get('teamLabels',{})
    for row in rows:
        require(row['leagueShortcut']==cfg['code'] and row['leagueSeason']==year,'wrong league or season')
        mid=row['matchID']; require(type(mid)==int and mid>0 and mid not in ids,'duplicate/invalid match'); ids.add(mid)
        a,b=row['team1'],row['team2']
        ta,tb=a['teamId'],b['teamId']
        require(type(ta)==int and type(tb)==int and ta>0 and tb>0 and ta!=tb,'invalid teams')
        rnd=row['group']['groupOrderID']; require(type(rnd)==int and 1<=rnd<=17,'unknown UCL round')
        pair=(0 if rnd<=8 else rnd,*sorted((ta,tb))); require(pair not in pairs,'duplicate pairing'); pairs.add(pair)
        (league_rounds[rnd] if rnd<=8 else knockout.setdefault(rnd,[])).extend((ta,tb))
        start=dt.datetime.fromisoformat(row['matchDateTimeUTC'].replace('Z','+00:00'))
        require(start.tzinfo is not None and start.year in (year,year+1),'invalid match time')
        start=start.astimezone(dt.timezone.utc)
        ka,kb=f'team:{ta}',f'team:{tb}'
        la=aliases.get(str(ta),tag(a['teamName'])); lb=aliases.get(str(tb),tag(b['teamName']))
        state=status(row.get('status'))
        info='OpenLigaDB (https://www.openligadb.de/) · ODbL 1.0 · 경기 종료 시각은 시작 후 2시간으로 추정'
        normalized=event(f"{cfg['id']}:{period}:{mid}",f'{la} vs {lb}',period,start.isoformat(),
            (start+dt.timedelta(hours=2)).isoformat(),False,cfg['timezone'],[ka,kb],state,info)
        normalized['tagLabels']={ka:la,kb:lb}
        out.append(normalized)
    roster=set(league_rounds[1])
    require(len(roster)==36 and all(len(v)==36 and set(v)==roster for v in league_rounds.values()),'partial league phase')
    for rnd,v in knockout.items():
        require(len(v)==expected[rnd]*2 and len(v)==len(set(v)) and set(v)<=roster,'partial knockout round')
    require(not knockout or set(knockout)==set(range(9,max(knockout)+1)),'missing knockout round')
    return out
def generic(cfg,period,body):
    """JSON/CSV/API adapter for explicitly mapped, full snapshots (not deltas).
    ICS is supported for standalone VEVENTs; unsupported recurrence/duration rejected, never truncated."""
    kind=cfg['kind']; mapping=cfg.get('mapping',{})
    if kind=='ics':
        from icalendar import Calendar
        calendar=Calendar.from_ical(body)
        require(calendar.name=='VCALENDAR' and (not calendar.get('METHOD') or str(calendar.get('METHOD','')).upper()=='PUBLISH'),'not full calendar')
        rows=[]
        for item in calendar.walk('VEVENT'):
            require(not any(item.get(k) is not None for k in ('RRULE','RDATE','EXDATE','RECURRENCE-ID','DURATION')),'unsupported recurring/duration event')
            start=item.decoded('DTSTART'); end=item.decoded('DTEND')
            all_day=not isinstance(start,dt.datetime)
            require(all_day== (not isinstance(end,dt.datetime)),'inconsistent span')
            if not all_day:
                require(start.tzinfo is not None and end.tzinfo is not None,'floating time unsupported')
            rows.append(dict(id=str(item['UID']),title=str(item['SUMMARY']),start=start.isoformat(),end=end.isoformat(),allDay=all_day,
                status=str(item.get('STATUS','')),details=str(item.get('DESCRIPTION',''))))
    elif kind=='csv':
        rows=list(csv.DictReader(io.StringIO(body.decode('utf-8-sig'))))
    else:
        rows=json.loads(body)
        for key in cfg.get('rowsPath',[]): rows=rows[key]
    require(isinstance(rows,list) and len(rows)>=cfg['minCount'],'partial/empty snapshot')
    def get(row,key,default=None): return row.get(mapping.get(key,key),default)
    out=[]
    for row in rows:
        uid=str(get(row,'id','')); uid=f"{cfg['id']}:{period}:{uid}" if uid else ''
        all_day=str(get(row,'allDay',False)).lower() in {'true','1'}
        zone=cfg['timezone']; start=str(get(row,'start','')); end=str(get(row,'end',''))
        # One selection axis per feed: stable team, tournament or session IDs.
        tags=get(row,'tags',[])
        if isinstance(tags,str): tags=[t.strip() for t in tags.split('|') if t.strip()]
        require(isinstance(tags,list),'invalid selection tags')
        item=event(uid,str(get(row,'title','')),str(period),start,end,all_day,zone,tags,status(get(row,'status')),str(get(row,'details','')))
        if cfg.get('choiceLabels'):
            item['tagLabels']={t:cfg['choiceLabels'].get(t,t) for t in tags}
        out.append(item)
    return out
def validate(rows):
    require(isinstance(rows,list) and len(rows)>0,'empty feed')
    ids=set()
    for row in rows:
        rebuilt=event(row['id'],row['title'],row['period'],row['start'],row['end'],row['allDay'],row['zone'],row['tags'],row['status'],row.get('details',''))
        labels=row.get('tagLabels',{})
        require(isinstance(labels,dict) and set(labels)<=set(row['tags']) and
                all(isinstance(v,str) and 0<len(v)<=200 for v in labels.values()),'invalid selection labels')
        require(row['id'] not in ids,'duplicate uid'); ids.add(row['id'])
    return rows
def merge_period(previous,current,period):
    # Missing existing identities are not evidence of deletion. Require explicit cancellations.
    validate(current)
    before={x['id']:x for x in previous if x['period']==period}
    after={x['id']:x for x in current}
    require(set(before)<=set(after),'provider omitted existing IDs; retain last good period')
    return [x for x in previous if x['period']!=period]+current
def refresh_one(cfg, previous, now, fetch=download):
    kind=cfg['kind']; start=cfg['start']; rows=list(previous); errors=[]; accepted=[]
    if kind=='football':
        year=now.year-(now.month<7)
        years=sorted(set([max(start,year-1),max(start,year),max(start,year+1)]+[int(r['period'][:4]) for r in previous if int(r['period'][:4])>=year-1]))
    elif kind=='openligadb':
        year=now.year-(now.month<7)
        # A single centrally cached full-league request every six hours;
        # provider's last-change API requires individual matchday IDs, not one league token.
        # Probe the next season only near rollover; prior periods stay in the output.
        years=sorted(set([max(start,year)]+([max(start,year+1)] if now.month in (5,6) else [])))
    elif kind=='holidays': years=sorted(set([max(start,now.year-1),max(start,now.year),max(start,now.year+1)]))
    else: years=[now.year]
    for y in years:
        period=season_key(y) if kind in ('football','openligadb') else str(y)
        try:
            if kind=='football':
                body=fetch(f"https://raw.githubusercontent.com/openfootball/football.json/master/{period}/{cfg['code']}.json")
                fresh=football(cfg,y,body)
            elif kind=='openligadb':
                body=fetch(f"https://api.openligadb.de/getmatchdata/{cfg['code']}/{y}")
                fresh=openligadb(cfg,y,body)
            elif kind=='holidays':
                body=fetch(f'https://holidays.hyunbin.page/{y}.json'); fresh=holidays(cfg,y,body)
            else:
                headers={}
                if cfg.get('secretEnv'):
                    token=os.environ.get(cfg['secretEnv']); require(token,'secret not configured')
                    # Secret only used in this request, never in URL logs or output.
                    headers[cfg.get('secretHeader','Authorization')]=token
                body=fetch(cfg['url'].format(year=y),headers); fresh=generic(cfg,period,body)
            rows=merge_period(rows,fresh,period); accepted.append(period)
        except Exception as exc: errors.append((period,type(exc).__name__))
    return rows,accepted,errors
def load_previous(public,entry):
    if not entry:return []
    path=public/entry['path']; body=path.read_bytes()
    require(hashlib.sha256(body).hexdigest()==entry['sha256'],'previous hash mismatch')
    payload=json.loads(body); require(payload['id']==entry['id'],'identity mismatch')
    return validate(payload['events'])
def publish(root=ROOT,now=None,fetch=download):
    public=root/'public'; path=public/'catalog.json'; old=json.loads(path.read_text()) if path.exists() else {'entries':[]}
    prior={x['id']:x for x in old['entries']}; configs=json.loads((root/'providers.json').read_text())
    now=now or dt.datetime.now(dt.timezone.utc).date()
    output=[]; seen=set()
    for cfg in configs:
        slug=cfg['id']; require(re.fullmatch(r'[a-z0-9][a-z0-9.-]{1,95}',slug) and slug not in seen,'invalid catalog id'); seen.add(slug)
        require(cfg['category'] in CATEGORIES,'category')
        if cfg.get('approved') is not True or not cfg.get('terms') or not cfg.get('license'):
            if slug in prior: output.append({**prior[slug],'active':False})
            continue
        prev=load_previous(public,prior.get(slug))
        rows,accepted,errors=refresh_one(cfg,prev,now,fetch)
        print(slug,'accepted',accepted,'errors',errors,'retained/valid',len(rows),flush=True)
        if not rows: continue
        if not accepted:
            if slug in prior: output.append(prior[slug])
            continue
        rows=sorted(validate(rows),key=lambda r:(r['start'],r['id']))
        payload={'schema':1,'id':slug,'events':rows}
        content=json_bytes(payload); sha=hashlib.sha256(content).hexdigest()
        rel=f'feeds/{slug}/{sha}.json'
        atomic(public/rel,content)
        # Include historical team names so an existing selection is never remapped by roster reorder.
        choices=sorted({t for r in rows for t in r['tags']})
        entry=dict(id=slug,name=cfg['name'],category=cfg['category'],source=cfg['source'],license=cfg['license'],terms=cfg['terms'],
            active=True,color=cfg['color'],path=rel,sha256=sha,count=len(rows),choices=choices,
            periods=sorted({r['period'] for r in rows}))
        # Optional catalog fields are backward compatible with 0.10.36.
        for key in ('sport','choiceKind','coverage'):
            if key in cfg: entry[key]=cfg[key]
        labels={}
        for row in rows: labels.update(row.get('tagLabels',{}))
        if labels: entry['choiceLabels']=labels
        output.append(entry)
    # Removed catalog items remain addressable but unavailable; client retains old data.
    output.extend({**v,'active':False} for k,v in prior.items() if k not in seen)
    require(output or not old['entries'],'refuse empty catalog')
    atomic(path,json_bytes(dict(schema=1,entries=output)))
if __name__=='__main__': publish()

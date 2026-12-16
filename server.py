from flask import Flask,request,session,jsonify,send_from_directory
import os,sqlite3,secrets,hmac,time,csv,io
from datetime import date
from flask import Response
app=Flask(__name__); app.secret_key=os.environ.get('SECRET_KEY') or secrets.token_hex(32)
ADMIN=os.environ.get('ADMIN_PASSWORD'); DB=os.environ.get('DB_PATH','auction.db')
def fingerprint(token):
 return hmac.new(app.secret_key.encode(),token.encode(),'sha256').hexdigest()
def valid_team(c):
 t=c.execute('SELECT token FROM teams WHERE name=?',(session.get('team'),)).fetchone()
 return bool(t and hmac.compare_digest(fingerprint(t['token']),session.get('team_token','')))
def db():
 c=sqlite3.connect(DB,timeout=15); c.row_factory=sqlite3.Row; return c
with db() as c:
 c.executescript('''CREATE TABLE IF NOT EXISTS teams(name TEXT PRIMARY KEY,college TEXT,token TEXT,budget INTEGER DEFAULT 10000,points INTEGER DEFAULT 0); CREATE TABLE IF NOT EXISTS players(id INTEGER PRIMARY KEY,name TEXT,role TEXT,overseas INTEGER,base INTEGER,points INTEGER,status TEXT DEFAULT 'pending',owner TEXT,price INTEGER); CREATE TABLE IF NOT EXISTS live(id INTEGER PRIMARY KEY CHECK(id=1),player INTEGER,bid INTEGER,leader TEXT,deadline REAL); INSERT OR IGNORE INTO live VALUES(1,NULL,0,NULL,0);''')
 c.execute('CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY CHECK(id=1), registration_open INTEGER NOT NULL DEFAULT 1)')
 c.execute('INSERT OR IGNORE INTO settings(id,registration_open) VALUES(1,1)')
 if 'auction_date' not in [r[1] for r in c.execute('PRAGMA table_info(settings)')]:
  c.execute("ALTER TABLE settings ADD COLUMN auction_date TEXT NOT NULL DEFAULT ''")
 if not c.execute('SELECT 1 FROM players').fetchone():
  import csv
  from pathlib import Path
  with open(Path(__file__).with_name('players.csv'),encoding='utf-8-sig') as f:
   for r in csv.DictReader(f):
    c.execute('INSERT INTO players(id,name,role,overseas,base,points) VALUES(?,?,?,?,?,?)',(int(r['ID']),r['Player'],{'BAT':'Batter','BOWL':'Bowler','AR':'All-rounder','WK':'Wicketkeeper'}[r['Role']],int(r['Eligibility']=='Overseas'),round(float(r['Mock base price (Cr)'])*100),int(r['Illustrative rating'])))

@app.get('/')
def home(): return send_from_directory('.', 'index.html')
@app.get('/dashboard')
def dashboard(): return send_from_directory(app.root_path, 'dashboard.html')
@app.get('/state')
def state():
 with db() as c:
  return jsonify(teams=[dict(x) for x in c.execute('SELECT name,college,budget,points FROM teams ORDER BY points DESC')],players=[dict(x) for x in c.execute('SELECT * FROM players')],live=dict(c.execute('SELECT * FROM live').fetchone()),auction_date=c.execute('SELECT auction_date FROM settings').fetchone()[0],registration_open=bool(c.execute('SELECT registration_open FROM settings').fetchone()[0]),me=session.get('team') if valid_team(c) else None,admin=session.get('admin',False),now=time.time())
@app.post('/action')
def action():
 d=request.get_json(); a=d.get('action'); c=db()
 try:
  c.execute('BEGIN IMMEDIATE'); l=c.execute('SELECT * FROM live').fetchone()
  if session.get('team') and not valid_team(c): session.clear()
  if a=='register':
   if not c.execute('SELECT registration_open FROM settings').fetchone()[0]: raise ValueError('Registration is closed')
   n=d['name'].strip(); college=d['college'].strip(); pw=d['password'];
   if not n or not college or len(pw)<8 or len(n)>40 or len(college)>100: raise ValueError('Enter team, college and password (8+ characters)')
   if c.execute('SELECT COUNT(*) FROM teams').fetchone()[0]>=10: raise ValueError('Registration full')
   from werkzeug.security import generate_password_hash
   c.execute('INSERT INTO teams(name,college,token) VALUES(?,?,?)',(n,college,generate_password_hash(pw))); session.clear(); session['team']=n; session['team_token']=fingerprint(c.execute('SELECT token FROM teams WHERE name=?',(n,)).fetchone()[0])
  elif a=='login':
   from werkzeug.security import check_password_hash
   t=c.execute('SELECT * FROM teams WHERE name=?',(d['name'],)).fetchone()
   if not t or not check_password_hash(t['token'],d['password']): raise ValueError('Invalid login')
   session.clear(); session['team']=t['name']; session['team_token']=fingerprint(t['token'])
  elif a=='admin':
   if not ADMIN or not hmac.compare_digest(d['password'],ADMIN): raise ValueError('Invalid admin password or server not configured')
   session.clear(); session['admin']=True
  elif a=='logout': session.clear()
  elif a=='bid':
   n=session.get('team'); t=c.execute('SELECT * FROM teams WHERE name=?',(n,)).fetchone(); p=c.execute('SELECT * FROM players WHERE id=?',(l['player'],)).fetchone()
   if d.get('player')!=l['player'] or d.get('amount')!=(l['bid']+50 if l['leader'] else (p['base'] if p else None)): raise ValueError('Bid changed; check latest price')
   if not t or not p or time.time()>=l['deadline'] or l['leader']==n: raise ValueError('Bid unavailable')
   amount=l['bid']+50 if l['leader'] else p['base']; count,foreign=c.execute('SELECT COUNT(*),COALESCE(SUM(overseas),0) FROM players WHERE owner=?',(n,)).fetchone()
   if count>=11 or (p['overseas'] and foreign>=4) or amount>t['budget']-50*(10-count): raise ValueError('Squad or budget limit reached')
   c.execute('UPDATE live SET bid=?,leader=?,deadline=?',(amount,n,time.time()+15))
  elif session.get('admin'):
   if a in ('reset_auction','reset_all','delete_team'):
    if d.get('confirm')!=a: raise ValueError('Confirmation required')
    if a=='delete_team':
     n=d.get('name')
     if not c.execute('SELECT 1 FROM teams WHERE name=?',(n,)).fetchone(): raise ValueError('Team not found')
     if l['player'] is not None: raise ValueError('Close current auction before deleting a team')
     c.execute("UPDATE players SET status='pending',owner=NULL,price=NULL WHERE owner=?",(n,))
     c.execute('DELETE FROM teams WHERE name=?',(n,))
    else:
     c.execute('UPDATE live SET player=NULL,bid=0,leader=NULL,deadline=0')
     c.execute("UPDATE players SET status='pending',owner=NULL,price=NULL")
     if a=='reset_all':
      c.execute('DELETE FROM teams')
      c.execute('UPDATE settings SET registration_open=1')
     else: c.execute('UPDATE teams SET budget=10000,points=0')
   elif a=='reload_roster':
    if d.get('confirm')!='reload_roster': raise ValueError('Confirmation required')
    if l['player'] is not None or c.execute("SELECT 1 FROM players WHERE owner IS NOT NULL OR status='sold'").fetchone(): raise ValueError('Export results and reset auction before replacing player list')
    from pathlib import Path
    with open(Path(__file__).with_name('players.csv'),encoding='utf-8-sig') as f:
     roster=list(csv.DictReader(f))
    c.execute('DELETE FROM players')
    for r in roster:
     c.execute('INSERT INTO players(id,name,role,overseas,base,points) VALUES(?,?,?,?,?,?)',(int(r['ID']),r['Player'],{'BAT':'Batter','BOWL':'Bowler','AR':'All-rounder','WK':'Wicketkeeper'}[r['Role']],int(r['Eligibility']=='Overseas'),round(float(r['Mock base price (Cr)'])*100),int(r['Illustrative rating'])))
   elif a=='set_date':
    value=d.get('date','')
    if not isinstance(value,str) or (value and date.fromisoformat(value).isoformat()!=value): raise ValueError('Invalid auction date')
    c.execute('UPDATE settings SET auction_date=?',(value,))
   elif a in ('close_registration','open_registration'):
    c.execute('UPDATE settings SET registration_open=?',(int(a=='open_registration'),))
   elif a=='start':
    if l['player'] is not None: raise ValueError('Close current player first')
    p=c.execute("SELECT * FROM players WHERE id=? AND status IN ('pending','unsold')",(d['id'],)).fetchone()
    if not p: raise ValueError('Player unavailable')
    c.execute('UPDATE live SET player=?,bid=?,leader=NULL,deadline=?',(p['id'],p['base'],time.time()+15))
   elif a=='close':
    if l['player'] is None or time.time()<l['deadline']: raise ValueError('Wait for countdown')
    if l['leader']:
     p=c.execute('SELECT * FROM players WHERE id=?',(l['player'],)).fetchone(); c.execute("UPDATE players SET status='sold',owner=?,price=? WHERE id=?",(l['leader'],l['bid'],p['id'])); c.execute('UPDATE teams SET budget=budget-?,points=points+? WHERE name=?',(l['bid'],p['points'],l['leader']))
    else: c.execute("UPDATE players SET status='unsold' WHERE id=?",(l['player'],))
    c.execute('UPDATE live SET player=NULL,bid=0,leader=NULL,deadline=0')
   elif a=='add':
    base=int(d['base']); pts=int(d['points']); name=d['name'].strip(); role=d['role']; overseas=int(d['overseas'])
    if not name or base<50 or base>10000 or not 0<=pts<=100 or overseas not in (0,1) or role not in ['Batter','Bowler','All-rounder','Wicketkeeper']: raise ValueError('Invalid player data')
    c.execute('INSERT INTO players(name,role,overseas,base,points) VALUES(?,?,?,?,?)',(name,role,overseas,base,pts))
   else: raise ValueError('Unknown action')
  else: raise ValueError('Not authorised')
  c.commit(); return jsonify(ok=True)
 except (ValueError,KeyError,TypeError,sqlite3.IntegrityError) as e: c.rollback(); return jsonify(error=str(e)),400
 finally: c.close()
@app.get('/export')
def export():
 if not session.get('admin'): return 'Not authorised',403
 def safe(v):
  return "'"+v if isinstance(v,str) and v.lstrip().startswith(('=','+','-','@')) else v
 out=io.StringIO(); w=csv.writer(out)
 w.writerow(['Rank','Team','College','Balance (Cr)','Points','Players','Purchased players (price Cr)'])
 with db() as c:
  c.execute('BEGIN')
  for i,t in enumerate(c.execute('SELECT * FROM teams ORDER BY points DESC,name'),1):
   ps=c.execute('SELECT name,price FROM players WHERE owner=? ORDER BY id',(t['name'],)).fetchall()
   w.writerow([i,safe(t['name']),safe(t['college']),t['budget']/100,t['points'],len(ps),safe('; '.join(f"{p['name']} ({p['price']/100:.2f})" for p in ps))])
 return Response('\ufeff'+out.getvalue(),mimetype='text/csv',headers={'Content-Disposition':'attachment; filename=SRNMC_results.csv','Cache-Control':'no-store'})
if __name__=='__main__': app.run(host='0.0.0.0',port=int(os.environ.get('PORT',8000)))

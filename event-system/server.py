#!/usr/bin/env python3
"""Fidelity Academy voting: SQLite-backed, atomic ballots; no voter-to-choice mapping."""
import argparse, base64, csv, hashlib, hmac, io, json, os, secrets, sqlite3, threading, time
from contextlib import contextmanager
from datetime import datetime, timezone
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse
from PIL import Image, ImageOps, UnidentifiedImageError

ROOT=Path(__file__).resolve().parent
DEFAULTS={'phase':'submission','quota':2,'require_full':True,'allow_same':False,'allow_split':False,'results_public':False,'deadline':'2027-01-08T20:00:00+08:00'}
class Problem(Exception):
 def __init__(self, message, status=400): self.message,self.status=message,status

def now(): return datetime.now(timezone.utc).isoformat(timespec='seconds')
def digest(s): return hashlib.sha256(s.encode()).hexdigest()
def code(): return '-'.join(secrets.token_hex(3).upper() for _ in range(3))
def clean(v,n=100):
 if not isinstance(v,str): raise Problem('欄位格式不正確')
 return v.strip()[:n]

class Store:
 def __init__(self,path):
  self.path=Path(path);self.path.mkdir(parents=True,exist_ok=True);os.chmod(self.path,0o700)
  self.db=self.path/'vote.sqlite3';self.media=self.path/'uploads';self.media.mkdir(exist_ok=True)
  with self.connect() as c:
   c.executescript('''PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS config(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS voters(id INTEGER PRIMARY KEY,name TEXT NOT NULL,employee_id TEXT NOT NULL DEFAULT '',source TEXT NOT NULL CHECK(source IN ('original','added')),note TEXT NOT NULL DEFAULT '',code_hash TEXT UNIQUE NOT NULL,active INTEGER NOT NULL DEFAULT 1,used INTEGER NOT NULL DEFAULT 0,submissions INTEGER NOT NULL DEFAULT 0,created TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS employee_unique ON voters(employee_id) WHERE employee_id<>'';
CREATE TABLE IF NOT EXISTS teams(id INTEGER PRIMARY KEY,name TEXT NOT NULL,members TEXT NOT NULL,slogan TEXT NOT NULL,photo TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',uploader INTEGER,created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS ballots(id TEXT PRIMARY KEY,created_day TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS choices(ballot_id TEXT NOT NULL REFERENCES ballots(id),team_id INTEGER NOT NULL REFERENCES teams(id),quantity INTEGER NOT NULL CHECK(quantity>0),PRIMARY KEY(ballot_id,team_id));
CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY,role TEXT NOT NULL,voter_id INTEGER,csrf TEXT NOT NULL,expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,action TEXT NOT NULL,target TEXT NOT NULL,detail TEXT NOT NULL,created TEXT NOT NULL);
''')
   for k,v in DEFAULTS.items():c.execute('INSERT OR IGNORE INTO config VALUES(?,?)',(k,json.dumps(v)))
   columns={r['name'] for r in c.execute('PRAGMA table_info(voters)')}
   for name,decl in [('ballot_ref','TEXT'),('edits','INTEGER NOT NULL DEFAULT 0'),('checked_in','TEXT')]:
    if name not in columns:c.execute(f'ALTER TABLE voters ADD COLUMN {name} {decl}')
   for r in c.execute("SELECT id FROM voters WHERE employee_id=''").fetchall():c.execute('UPDATE voters SET employee_id=? WHERE id=?',(f"EVENT-{r['id']:05d}",r['id']))
 def connect(self):
  c=sqlite3.connect(self.db,timeout=15,isolation_level=None);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON');return c
 @contextmanager
 def transaction(self):
  c=self.connect()
  try:c.execute('BEGIN IMMEDIATE');yield c;c.commit()
  except BaseException:c.rollback();raise
  finally:c.close()
 def config(self,c):return {r['key']:json.loads(r['value']) for r in c.execute('SELECT * FROM config')}
 def log(self,c,action,target,detail=''):c.execute('INSERT INTO audit(action,target,detail,created) VALUES(?,?,?,?)',(action,str(target),detail,now()))
 def add_voter(self,c,name,employee_id='',source='added',note='',confirmed=False):
  name,employee_id=clean(name,80),clean(employee_id,80).upper()
  if not name:raise Problem('請填寫姓名')
  if employee_id and c.execute('SELECT 1 FROM voters WHERE employee_id=?',(employee_id,)).fetchone():raise Problem('員工編號已存在，請先核對名單',409)
  if c.execute('SELECT 1 FROM voters WHERE name=?',(name,)).fetchone() and not confirmed:raise Problem('已有同名人員，請檢查是否重複；確認是不同人員後才勾選同名確認',409)
  raw=code();cur=c.execute('INSERT INTO voters(name,employee_id,source,note,code_hash,created) VALUES(?,?,?,?,?,?)',(name,employee_id,source,clean(note,300),digest(raw),now()))
  if not employee_id:
   employee_id=f'EVENT-{cur.lastrowid:05d}';c.execute('UPDATE voters SET employee_id=? WHERE id=?',(employee_id,cur.lastrowid))
  self.log(c,'新增投票資格',cur.lastrowid,source)
  return {'id':cur.lastrowid,'name':name,'employee_id':employee_id,'code':raw}
 def cast(self,voter_id,items,revise=False):
  if not isinstance(items,list) or not items or len(items)>10:raise Problem('請選擇參賽隊伍')
  with self.transaction() as c:
   cfg=self.config(c);v=c.execute('SELECT * FROM voters WHERE id=?',(voter_id,)).fetchone()
   if not v or not v['active']:raise Problem('投票資格已停用，請聯絡工作人員',403)
   if datetime.now(timezone.utc)>=datetime.fromisoformat(cfg['deadline']):raise Problem('投票已於活動當晚 20:00 截止',409)
   if cfg['phase']!='voting':raise Problem('目前尚未開放投票或投票已截止',409)
   if c.execute("SELECT count(*) FROM teams WHERE status='approved'").fetchone()[0]<2:raise Problem('參賽隊伍不足兩隊，目前無法投票，請聯絡工作人員',409)
   remaining=cfg['quota'] if revise else cfg['quota']-v['used']
   if revise and (not v['ballot_ref'] or v['edits']>=1 or v['used']!=cfg['quota']):raise Problem('僅完成投票且尚未修改者可修改一次',409)
   if not revise and (remaining<=0 or (not cfg['allow_split'] and v['submissions'])):raise Problem('此投票資格已完成投票，不能再次送出',409)
   seen=set();total=0
   for item in items:
    if not isinstance(item,dict) or type(item.get('id'))!=int or type(item.get('quantity'))!=int:raise Problem('選票格式不正確')
    tid,q=item['id'],item['quantity']
    if tid in seen or q<1 or q>cfg['quota']:raise Problem('選票內容重複或票數不正確')
    seen.add(tid);total+=q
    if not cfg['allow_same'] and q!=1:raise Problem('每隊僅能投一票，請選擇不同隊伍')
    if not c.execute("SELECT 1 FROM teams WHERE id=? AND status='approved'",(tid,)).fetchone():raise Problem('隊伍已下架，請重新選擇',409)
   if total>remaining:raise Problem('超過可用票數')
   if cfg['require_full'] and total!=remaining:raise Problem(f'請選滿 {remaining} 票後一併送出')
   if revise:
    c.execute('DELETE FROM choices WHERE ballot_id=?',(v['ballot_ref'],))
    c.execute('DELETE FROM ballots WHERE id=?',(v['ballot_ref'],))
   receipt=secrets.token_urlsafe(16)
   c.execute('INSERT INTO ballots VALUES(?,?)',(receipt,now()[:10]))
   c.executemany('INSERT INTO choices VALUES(?,?,?)',[(receipt,it['id'],it['quantity']) for it in items])
   consumed=total if cfg['allow_split'] else remaining
   if revise:c.execute('UPDATE voters SET ballot_ref=?,edits=edits+1 WHERE id=?',(receipt,voter_id))
   else:c.execute('UPDATE voters SET used=used+?,submissions=submissions+1,ballot_ref=? WHERE id=?',(consumed,receipt,voter_id))
   # Deliberately no ballot ID, team IDs, or precise voting timestamp in voter/audit records.
   return {'receipt':receipt,'remaining':remaining-consumed,'complete':remaining-consumed==0,'revised':revise}

class App(ThreadingHTTPServer):
 def __init__(self,addr,store,password,demo=False):
  self.event_helpers=(Problem,now,clean);self.store,self.password,self.demo=store,password,demo;self.attempts={};self.limiter_lock=threading.Lock();super().__init__(addr,Handler)
class Handler(BaseHTTPRequestHandler):
 server_version='FidelityAcademy'
 def log_message(self,*args):pass # Do not log credentials, codes, or ballots.
 def headers_common(self):
  self.send_header('X-Content-Type-Options','nosniff');self.send_header('Referrer-Policy','same-origin');self.send_header('X-Frame-Options','DENY')
  self.send_header('Content-Security-Policy',"default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
 def respond(self,value,status=200,cookie=None):
  data=json.dumps(value,ensure_ascii=False).encode();self.send_response(status);self.headers_common();self.send_header('Content-Type','application/json; charset=utf-8');self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(data)))
  if cookie:self.send_header('Set-Cookie',cookie)
  self.end_headers();self.wfile.write(data)
 def body(self):
  try:n=int(self.headers.get('Content-Length','0'))
  except ValueError:raise Problem('無效請求')
  if not 0<n<=15_000_000:raise Problem('檔案或請求過大',413)
  if 'application/json' not in self.headers.get('Content-Type',''):raise Problem('只接受 JSON 請求',415)
  try:return json.loads(self.rfile.read(n))
  except (ValueError,UnicodeDecodeError):raise Problem('無效 JSON')
 def session(self,admin=False,write=False):
  try:cookie=SimpleCookie(self.headers.get('Cookie',''));raw=cookie['fidelity_session'].value
  except (KeyError,ValueError):raise Problem('請先登入',401)
  with self.server.store.connect() as c:
   s=c.execute('SELECT * FROM sessions WHERE token_hash=? AND expires>?',(digest(raw),time.time())).fetchone()
   if not s or (admin and s['role']!='admin'):raise Problem('請先登入'+('管理後台' if admin else ''),401)
   if s['role']=='voter':
    v=c.execute('SELECT active FROM voters WHERE id=?',(s['voter_id'],)).fetchone()
    if not v or not v['active']:raise Problem('投票資格已停用',403)
   if write and not hmac.compare_digest(self.headers.get('X-CSRF-Token',''),s['csrf']):raise Problem('頁面驗證已失效，請重新登入',403)
   return dict(s)
 def same_origin(self):
  origin=self.headers.get('Origin')
  if origin and urlparse(origin).netloc!=self.headers.get('Host'):raise Problem('來源驗證失敗',403)
 def login(self,data,admin=False):
  key=(self.client_address[0],admin)
  with self.server.limiter_lock:
   attempts=[t for t in self.server.attempts.get(key,[]) if t>time.time()-600]
   if len(attempts)>=12:raise Problem('嘗試過於頻繁，請十分鐘後再試',429)
   attempts.append(time.time());self.server.attempts[key]=attempts
  voter_id=None
  if admin:
   if not hmac.compare_digest(str(data.get('password','')),self.server.password):raise Problem('管理密碼不正確',401)
  else:
   raw=clean(data.get('code',''),80).upper().replace(' ','')
   employee_id=clean(data.get('employee_id',''),80).upper()
   if not employee_id:raise Problem('請填寫 Employee ID 或活動識別碼',401)
   with self.server.store.connect() as c:v=c.execute('SELECT * FROM voters WHERE code_hash=? AND employee_id=? COLLATE NOCASE',(digest(raw),employee_id)).fetchone()
   if not v or not v['active']:raise Problem('Employee ID 或投票碼不正確，或資格已停用，請洽工作人員',401)
   voter_id=v['id']
  token,csrf=secrets.token_urlsafe(32),secrets.token_urlsafe(24)
  with self.server.store.transaction() as c:
   c.execute('DELETE FROM sessions WHERE expires<?',(time.time(),));c.execute('INSERT INTO sessions VALUES(?,?,?,?,?)',(digest(token),'admin' if admin else 'voter',voter_id,csrf,time.time()+28800))
  secure='; Secure' if os.environ.get('COOKIE_SECURE')=='1' else ''
  self.respond({'ok':True,'csrf':csrf,'role':'admin' if admin else 'voter'},cookie=f'fidelity_session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=28800{secure}')
 def do_GET(self):
  try:self.get()
  except Problem as e:self.respond({'error':e.message},e.status)
  except Exception:self.respond({'error':'系統暫時無法處理，請稍後再試'},500)
 def get(self):
  path=urlparse(self.path).path;st=self.server.store
  from events import routes
  if routes(self,path):return
  if path=='/api/public':
   with st.connect() as c:
    cfg=st.config(c);teams=[dict(r) for r in c.execute("SELECT id,name,members,slogan,photo FROM teams WHERE status='approved' ORDER BY id")]
    if cfg['results_public']:
     counts={r['team_id']:r['votes'] for r in c.execute('SELECT team_id,SUM(quantity) votes FROM choices GROUP BY team_id')}
     for t in teams:t['votes']=counts.get(t['id'],0)
   return self.respond({'config':cfg,'teams':teams,'demo':self.server.demo})
  if path=='/api/me':
   s=self.session()
   with st.connect() as c:
    cfg=st.config(c)
    if s['role']=='voter':
     v=c.execute('SELECT name,used,edits,ballot_ref FROM voters WHERE id=?',(s['voter_id'],)).fetchone()
     own=[dict(r) for r in c.execute('SELECT id,name,members,slogan,photo,status FROM teams WHERE uploader=? ORDER BY id DESC',(s['voter_id'],))]
     return self.respond({'role':'voter','csrf':s['csrf'],'name':v['name'],'remaining':max(0,cfg['quota']-v['used']),'uploads':own,'can_revise':bool(v['used']==cfg['quota'] and v['edits']==0 and v['ballot_ref']),'edits':v['edits']})
   return self.respond({'role':'admin','csrf':s['csrf']})
  if path=='/api/admin/lottery-participants':
   self.session(admin=True)
   with st.connect() as c:
    rows=[dict(r) for r in c.execute("SELECT employee_id,name,checked_in FROM voters WHERE checked_in IS NOT NULL AND active=1 AND note NOT LIKE '%無抽獎%' ORDER BY employee_id")]
   return self.respond({'participants':rows,'count':len(rows),'updated_at':now(),'rule':'已簽到且有效資格；排除名單註記無抽獎者'})
  if path=='/api/admin':
   self.session(admin=True)
   with st.connect() as c:
    voters=[dict(r) for r in c.execute('SELECT id,name,employee_id,source,note,active,used,created,checked_in FROM voters ORDER BY id')]
    teams=[dict(r) for r in c.execute('SELECT * FROM teams ORDER BY id')]
    counts={r['team_id']:r['votes'] for r in c.execute('SELECT team_id,SUM(quantity) votes FROM choices GROUP BY team_id')}
    for t in teams:t['votes']=counts.get(t['id'],0)
    return self.respond({'voters':voters,'teams':teams,'config':st.config(c),'audit':[dict(r) for r in c.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 100')],'ballots':c.execute('SELECT count(*) FROM ballots').fetchone()[0]})
  if path.startswith('/uploads/'):
   name=path.split('/')[-1]
   with st.connect() as c:t=c.execute('SELECT status,uploader FROM teams WHERE photo=?',('/uploads/'+name,)).fetchone()
   if not t:raise Problem('圖片不存在',404)
   if t['status']!='approved':
    s=self.session()
    if s['role']!='admin' and s['voter_id']!=t['uploader']:raise Problem('無法存取',403)
   return self.file(st.media/name,'image/jpeg',private=t['status']!='approved')
  if path in ('/','/admin'):path='/index.html'
  rel=path.lstrip('/');p=(ROOT/'public'/rel).resolve()
  if not p.is_relative_to((ROOT/'public').resolve()):raise Problem('找不到頁面',404)
  types={'.html':'text/html; charset=utf-8','.css':'text/css; charset=utf-8','.js':'text/javascript; charset=utf-8','.woff2':'font/woff2','.png':'image/png','.jpg':'image/jpeg','.svg':'image/svg+xml'}
  return self.file(p,types.get(p.suffix,'application/octet-stream'))
 def file(self,p,ctype,private=False):
  if not p.is_file():raise Problem('找不到檔案',404)
  b=p.read_bytes();self.send_response(200);self.headers_common();self.send_header('Content-Type',ctype);self.send_header('Cache-Control','private, no-store' if private else 'no-cache');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def do_POST(self):
  try:self.same_origin();self.post(urlparse(self.path).path,self.body())
  except Problem as e:self.respond({'error':e.message},e.status)
  except sqlite3.IntegrityError:self.respond({'error':'資料重複，請重新檢查'},409)
  except Exception:self.respond({'error':'系統暫時無法處理，請稍後再試'},500)
 def post(self,path,d):
  st=self.server.store
  from events import routes
  if routes(self,path,d):return
  if not isinstance(d,dict):raise Problem('無效請求')
  if path=='/api/login':return self.login(d)
  if path=='/api/admin/login':return self.login(d,True)
  if path=='/api/logout':
   s=self.session(write=True)
   with st.transaction() as c:c.execute('DELETE FROM sessions WHERE token_hash=?',(s['token_hash'],))
   return self.respond({'ok':True},cookie='fidelity_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0')
  if path in ('/api/vote','/api/vote/revise'):
   s=self.session(write=True)
   if s['role']!='voter':raise Problem('管理者不可代替投票人投票',403)
   return self.respond(st.cast(s['voter_id'],d.get('choices'),path.endswith('/revise')))
  if path=='/api/teams/edit':
   auth=self.session(write=True)
   if auth['role']!='voter':raise Problem('請使用本人投票資格',403)
   with st.transaction() as c:
    cfg=st.config(c)
    if cfg['phase']=='closed' or datetime.now(timezone.utc)>=datetime.fromisoformat(cfg['deadline']):raise Problem('參賽資料編輯已截止',409)
    team=c.execute('SELECT * FROM teams WHERE id=? AND uploader=?',(d.get('id'),auth['voter_id'])).fetchone()
    if not team:raise Problem('無法編輯其他人的隊伍',403)
    if not isinstance(d.get('slogan'),str) or len(d['slogan'].strip())>12 or '\n' in d['slogan'] or '\r' in d['slogan']:raise Problem('拉票口號最多12字，含標點與空格，請使用單行')
    fields=[clean(d.get(k,''),n) for k,n in [('name',40),('members',160),('slogan',100)]]
    if not all(fields):raise Problem('請完整填寫參賽資料')
    if d.get('photo'):
     try:
      raw=base64.b64decode(d['photo'],validate=True)
      if len(raw)>10*1024*1024:raise Problem('照片超過10MB')
      with Image.open(io.BytesIO(raw)) as im:
       if im.format not in ('JPEG','PNG','WEBP') or im.width*im.height>30_000_000 or min(im.size)<200:raise Problem('照片格式或尺寸不符合')
       im=ImageOps.exif_transpose(im).convert('RGB');im.thumbnail((2400,2400));out=io.BytesIO();im.save(out,'JPEG',quality=90)
      filename=secrets.token_hex(20)+'.jpg';(st.media/filename).write_bytes(out.getvalue())
      c.execute('UPDATE teams SET photo=? WHERE id=?',('/uploads/'+filename,team['id']))
     except (ValueError,OSError,Image.DecompressionBombError):raise Problem('照片無法讀取')
    c.execute('UPDATE teams SET name=?,members=?,slogan=? WHERE id=?',(*fields,team['id']))
    st.log(c,'本人編輯參賽資訊',team['id'])
   return self.respond({'ok':True})
  if path=='/api/teams':
   s=self.session(write=True)
   if s['role']!='voter':raise Problem('請使用投票人資格投稿',403)
   with st.connect() as c:
    if st.config(c)['phase']!='submission':raise Problem('目前未開放投稿',409)
    if c.execute("SELECT count(*) FROM teams WHERE uploader=? AND status<>'rejected'",(s['voter_id'],)).fetchone()[0]>=1:raise Problem('您已有一份投稿，修改請聯絡工作人員',409)
   if not isinstance(d.get('slogan'),str) or len(d['slogan'].strip())>12 or '\n' in d['slogan'] or '\r' in d['slogan']:raise Problem('拉票口號最多12字，含標點與空格，請使用單行')
   name,members,slogan=clean(d.get('name',''),40),clean(d.get('members',''),160),clean(d.get('slogan',''),100)
   if not all((name,members,slogan)):raise Problem('請填寫隊名、成員與拉票口號')
   try:
    raw=base64.b64decode(d.get('photo',''),validate=True)
    if len(raw)>10*1024*1024:raise Problem('照片不得超過 10 MB',413)
    with Image.open(io.BytesIO(raw)) as im:
     if im.format not in ('JPEG','PNG','WEBP') or im.width*im.height>30_000_000 or min(im.size)<200:raise Problem('請上傳 200px 以上的 JPG、PNG 或 WebP 照片')
     im=ImageOps.exif_transpose(im).convert('RGB');im.thumbnail((2400,2400));out=io.BytesIO();im.save(out,'JPEG',quality=90)
   except (ValueError,UnidentifiedImageError,Image.DecompressionBombError,OSError):raise Problem('照片無法讀取，請重新選擇 JPG、PNG 或 WebP')
   filename=secrets.token_hex(20)+'.jpg';p=st.media/filename;p.write_bytes(out.getvalue())
   try:
    with st.transaction() as c:
     if st.config(c)['phase']!='submission' or c.execute("SELECT 1 FROM teams WHERE uploader=? AND status<>'rejected'",(s['voter_id'],)).fetchone():raise Problem('投稿狀態已變更，請重新整理',409)
     cur=c.execute('INSERT INTO teams(name,members,slogan,photo,uploader,created) VALUES(?,?,?,?,?,?)',(name,members,slogan,'/uploads/'+filename,s['voter_id'],now()));st.log(c,'隊伍投稿',cur.lastrowid)
   except BaseException:p.unlink(missing_ok=True);raise
   return self.respond({'ok':True,'id':cur.lastrowid},201)
  s=self.session(admin=True,write=True)
  if path=='/api/admin/voters':
   with st.transaction() as c:result=st.add_voter(c,d.get('name',''),d.get('employee_id',''),note=d.get('note',''),confirmed=d.get('confirmed') is True)
   return self.respond(result,201)
  if path=='/api/admin/import':
   rows=d.get('rows')
   if not isinstance(rows,list) or not 1<=len(rows)<=2000:raise Problem('請匯入 1–2000 位投票人員')
   issued=[]
   with st.transaction() as c:
    for row in rows:
     if not isinstance(row,dict):raise Problem('名單格式不正確')
     issued.append(st.add_voter(c,row.get('name',''),row.get('employee_id',''),'original',row.get('note',''),d.get('confirmed') is True))
    st.log(c,'匯入原始名單',len(issued))
   return self.respond({'issued':issued},201)
  if path=='/api/admin/voter':
   if type(d.get('id'))!=int:raise Problem('請選擇投票人員')
   with st.transaction() as c:
    v=c.execute('SELECT * FROM voters WHERE id=?',(d['id'],)).fetchone()
    if not v:raise Problem('找不到投票人員',404)
    if d.get('action') in ('checkin','undo_checkin'):
     checked=now() if d['action']=='checkin' else None
     if checked and v['checked_in']:raise Problem('此人已簽到，請勿重複操作',409)
     c.execute('UPDATE voters SET checked_in=? WHERE id=?',(checked,v['id']))
     st.log(c,'現場簽到' if checked else '取消簽到',v['id'])
    elif d.get('action')=='reissue':
     raw=code();c.execute('UPDATE voters SET code_hash=? WHERE id=?',(digest(raw),v['id']));c.execute('DELETE FROM sessions WHERE voter_id=?',(v['id'],));st.log(c,'補發投票碼',v['id'],'舊碼及登入失效；保留已用票數')
     return self.respond({'name':v['name'],'code':raw,'used':v['used']})
    if d.get('action') in ('checkin','undo_checkin'):return self.respond({'ok':True})
    if d.get('action') not in ('enable','disable'):raise Problem('無效操作')
    active=d['action']=='enable';c.execute('UPDATE voters SET active=? WHERE id=?',(int(active),v['id']));c.execute('DELETE FROM sessions WHERE voter_id=?',(v['id'],));st.log(c,'啟用資格' if active else '停用資格',v['id'])
   return self.respond({'ok':True})
  if path=='/api/admin/team':
   if d.get('status') not in ('approved','rejected','pending') or type(d.get('id'))!=int:raise Problem('無效隊伍操作')
   with st.transaction() as c:
    if c.execute('SELECT 1 FROM choices WHERE team_id=?',(d['id'],)).fetchone():raise Problem('已有選票的隊伍不可下架，請維持計票完整',409)
    if c.execute('UPDATE teams SET status=? WHERE id=?',(d['status'],d['id'])).rowcount!=1:raise Problem('隊伍不存在',404)
    st.log(c,'隊伍審核',d['id'],d['status'])
   return self.respond({'ok':True})
  if path=='/api/admin/config':
   cfg=d.get('config',{})
   cfg.setdefault('deadline',DEFAULTS['deadline'])
   if not isinstance(cfg,dict) or set(cfg)!=set(DEFAULTS):raise Problem('設定欄位不完整')
   if cfg['phase'] not in ('submission','voting','closed') or type(cfg['quota'])!=int or not 1<=cfg['quota']<=10:raise Problem('設定格式不正確')
   if any(type(cfg[k])!=bool for k in ('require_full','allow_same','allow_split','results_public')):raise Problem('規則格式不正確')
   try:
    deadline=datetime.fromisoformat(cfg['deadline'])
    if deadline.tzinfo is None:raise ValueError()
   except (ValueError,TypeError):raise Problem('截止時間需包含時區')
   if cfg['results_public'] and cfg['phase']!='closed':raise Problem('請先截止投票，再公布結果')
   with st.transaction() as c:
    old=st.config(c)
    if c.execute('SELECT count(*) FROM ballots').fetchone()[0] and any(cfg[k]!=old[k] for k in ('quota','require_full','allow_same','allow_split')):raise Problem('已有選票，票數規則已鎖定；如需改制請另開活動',409)
    if cfg['phase']=='voting' and c.execute("SELECT count(*) FROM teams WHERE status='approved'").fetchone()[0]<2:raise Problem('至少兩隊審核通過後才能開放投票')
    for k,v in cfg.items():c.execute('UPDATE config SET value=? WHERE key=?',(json.dumps(v),k))
    st.log(c,'活動設定','event',json.dumps(cfg,ensure_ascii=False))
   return self.respond({'ok':True})
  raise Problem('找不到功能',404)

def main():
 p=argparse.ArgumentParser();p.add_argument('--port',type=int,default=8788);p.add_argument('--host',default='127.0.0.1');p.add_argument('--data',default=str(ROOT/'.data'));p.add_argument('--demo',action='store_true');a=p.parse_args()
 st=Store(a.data);secretfile=st.path/'admin-password.txt'
 password=os.environ.get('ADMIN_PASSWORD')
 if not password:
  if not secretfile.exists():secretfile.write_text(secrets.token_urlsafe(24));os.chmod(secretfile,0o600)
  password=secretfile.read_text().strip()
 if len(password)<16 and a.host not in ('127.0.0.1','localhost','::1'):raise SystemExit('對外部署的 ADMIN_PASSWORD 必須至少 16 字元')
 if a.demo:
  with st.transaction() as c:
   if not c.execute('SELECT 1 FROM voters').fetchone():
    st.add_voter(c,'示範投票人');c.execute('UPDATE voters SET code_hash=? WHERE id=1',(digest('ACADEMY-DEMO-2027'),))
    for name,members,slogan,photo in [('今天不加班，只加票','示範同學三人組','把默契穿在身上，把歡笑留給今晚。','demo-ladies.jpg'),('復古不退流行','示範同學五人組','學院風有千百種，我們這一種剛剛好。','demo-gentlemen.jpg'),('此刻最有型','示範搭配小組','正好有你，正好一起出場。','demo-ladies.jpg')]:
     c.execute('INSERT INTO teams(name,members,slogan,photo,status,created) VALUES(?,?,?,?,?,?)',(name,members,slogan,'/assets/'+photo,'approved',now()))
    c.execute("UPDATE config SET value='\"voting\"' WHERE key='phase'")
 print(f'Fidelity voting: http://{a.host}:{a.port} ({"示範資料" if a.demo else "正式空白資料"})',flush=True)
 print(f'管理密碼檔案：{secretfile}（僅本機可讀，請勿上傳）',flush=True)
 App((a.host,a.port),st,password,a.demo).serve_forever()
if __name__=='__main__':main()

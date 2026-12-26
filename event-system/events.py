import base64,io,json,secrets
from PIL import Image,ImageOps

def routes(h,path,d=None):
 Problem,now,clean=h.server.event_helpers
 st=h.server.store
 with st.connect() as c:
  c.executescript('''CREATE TABLE IF NOT EXISTS event_photos(id INTEGER PRIMARY KEY,photo TEXT NOT NULL,caption TEXT NOT NULL,uploader INTEGER,status TEXT DEFAULT 'pending');CREATE TABLE IF NOT EXISTS prizes(id INTEGER PRIMARY KEY,name TEXT NOT NULL,quantity INTEGER NOT NULL);CREATE TABLE IF NOT EXISTS draw_rounds(id INTEGER PRIMARY KEY,prize TEXT NOT NULL,cycle INTEGER NOT NULL,winners TEXT NOT NULL,created TEXT NOT NULL);CREATE TABLE IF NOT EXISTS draw_state(id INTEGER PRIMARY KEY CHECK(id=1),cycle INTEGER NOT NULL);INSERT OR IGNORE INTO draw_state VALUES(1,1);CREATE TABLE IF NOT EXISTS draw_excluded(cycle INTEGER,voter INTEGER,PRIMARY KEY(cycle,voter));''')
 if path=='/api/upload-qr' and d is None:
  import sys,os
  from pathlib import Path
  sys.path.insert(0,str(Path(__file__).parent/'vendor'))
  import qrcode,qrcode.image.svg
  target=os.environ.get('PUBLIC_SITE_URL','http://'+h.headers.get('Host','127.0.0.1:8789')).rstrip('/')+'/events.html#upload'
  out=io.BytesIO();qrcode.make(target,image_factory=qrcode.image.svg.SvgPathImage,border=4).save(out);data=out.getvalue()
  h.send_response(200);h.headers_common();h.send_header('Content-Type','image/svg+xml');h.send_header('Content-Length',str(len(data)));h.end_headers();h.wfile.write(data);return True
 if path=='/api/wall' and d is None:
  with st.connect() as c:rows=[dict(r) for r in c.execute("SELECT ep.id,ep.photo,ep.caption,t.id team_id,t.name team_name,t.members,t.slogan FROM event_photos ep LEFT JOIN teams t ON t.photo='/uploads/'||ep.photo AND t.status='approved' WHERE ep.status='approved' ORDER BY ep.id DESC")]
  h.respond({'photos':rows});return True
 if path.startswith('/event-photo/') and d is None:
  with st.connect() as c:r=c.execute('SELECT * FROM event_photos WHERE id=?',(path.split('/')[-1],)).fetchone()
  if not r:raise Problem('圖片不存在',404)
  if r['status']!='approved':h.session(admin=True)
  h.file(st.media/r['photo'],'image/jpeg',r['status']!='approved');return True
 if path=='/api/event/admin' and d is None:
  h.session(admin=True)
  with st.connect() as c:
   cycle=c.execute('SELECT cycle FROM draw_state').fetchone()[0]
   eligible=c.execute("SELECT count(*) FROM voters WHERE checked_in IS NOT NULL AND active=1 AND note NOT LIKE '%無抽獎%' AND id NOT IN(SELECT voter FROM draw_excluded WHERE cycle=?)",(cycle,)).fetchone()[0]
   h.respond({'eligible':eligible,'cycle':cycle,'prizes':[dict(r) for r in c.execute('SELECT * FROM prizes')],'rounds':[dict(r) for r in c.execute('SELECT * FROM draw_rounds ORDER BY id DESC')],'photos':[dict(r) for r in c.execute('SELECT id,caption,status FROM event_photos ORDER BY id DESC')]})
  return True
 if d is None:return False
 if path=='/api/wall/upload':
  auth=h.session(write=True)
  if auth['role']!='voter':raise Problem('請用員工資格登入',403)
  try:
   raw=base64.b64decode(d.get('photo',''),validate=True)
   if len(raw)>10*1024*1024:raise ValueError()
   with Image.open(io.BytesIO(raw)) as im:
    if im.format not in ('JPEG','PNG','WEBP') or im.width*im.height>30_000_000:raise ValueError()
    im=ImageOps.exif_transpose(im).convert('RGB');im.thumbnail((2400,2400));out=io.BytesIO();im.save(out,'JPEG',quality=90)
  except Exception:raise Problem('請上傳10MB以下有效照片')
  filename=secrets.token_hex(20)+'.jpg';(st.media/filename).write_bytes(out.getvalue())
  with st.transaction() as c:
   c.execute('INSERT INTO event_photos(photo,caption,uploader) VALUES(?,?,?)',(filename,clean(d.get('caption',''),100),auth['voter_id']));st.log(c,'照片牆投稿',auth['voter_id'])
  h.respond({'ok':True});return True
 if not path.startswith('/api/event/'):return False
 h.session(admin=True,write=True)
 if path=='/api/event/prize':
  name=clean(d.get('name',''),80);q=d.get('quantity')
  if not name or type(q)!=int or not 1<=q<=104:raise Problem('請輸入獎項與1至104人的抽取人數')
  with st.transaction() as c:c.execute('INSERT INTO prizes(name,quantity) VALUES(?,?)',(name,q));st.log(c,'新增獎項',name)
 elif path=='/api/event/moderate':
  if d.get('status') not in ('approved','rejected'):raise Problem('審核狀態不正確')
  with st.transaction() as c:c.execute('UPDATE event_photos SET status=? WHERE id=?',(d['status'],d.get('id')));st.log(c,'照片牆審核',d.get('id'),d['status'])
 elif path=='/api/event/reset':
  if d.get('confirm') is not True:raise Problem('請確認加碼重置')
  with st.transaction() as c:c.execute('UPDATE draw_state SET cycle=cycle+1');st.log(c,'加碼獎重新加入','所有已簽到且具資格者','保留歷史得獎紀錄')
 elif path=='/api/event/draw':
  with st.transaction() as c:
   prize=c.execute('SELECT * FROM prizes WHERE id=?',(d.get('prize_id'),)).fetchone()
   if not prize:raise Problem('請先設定獎項')
   cycle=c.execute('SELECT cycle FROM draw_state').fetchone()[0]
   people=[dict(r) for r in c.execute("SELECT id,name,employee_id FROM voters WHERE checked_in IS NOT NULL AND active=1 AND note NOT LIKE '%無抽獎%' AND id NOT IN(SELECT voter FROM draw_excluded WHERE cycle=?)",(cycle,))]
   if len(people)<prize['quantity']:raise Problem('可抽獎人數不足，請調整獎項人數')
   chosen=secrets.SystemRandom().sample(people,prize['quantity'])
   c.executemany('INSERT INTO draw_excluded VALUES(?,?)',[(cycle,r['id']) for r in chosen])
   winners=[{'name':r['name'],'employee_id':r['employee_id']} for r in chosen]
   cur=c.execute('INSERT INTO draw_rounds(prize,cycle,winners,created) VALUES(?,?,?,?)',(prize['name'],cycle,json.dumps(winners,ensure_ascii=False),now()));st.log(c,'抽獎',cur.lastrowid,prize['name'])
  h.respond({'id':cur.lastrowid,'prize':prize['name'],'winners':winners});return True
 else:return False
 h.respond({'ok':True});return True

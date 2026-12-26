import sys,unittest,tempfile,threading,json,urllib.request,http.cookiejar,urllib.error,io,base64
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from server import Store,App
from PIL import Image
class EventsTest(unittest.TestCase):
 def test_lottery_and_wall(self):
  with tempfile.TemporaryDirectory() as tmp:
   st=Store(tmp)
   with st.transaction() as c:
    issued=[st.add_voter(c,'測試同學'+str(i),'EMP'+str(i),note='無抽獎' if i==3 else '') for i in range(4)]
    c.execute('UPDATE voters SET checked_in=? WHERE id IN(1,2,4)',('2027-01-08',))
   srv=App(('127.0.0.1',0),st,'test-password-123456');threading.Thread(target=srv.serve_forever,daemon=True).start()
   op=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()));base='http://127.0.0.1:'+str(srv.server_port);csrf=''
   def req(path,d=None):
    r=urllib.request.Request(base+path,data=json.dumps(d).encode() if d is not None else None,headers={'Content-Type':'application/json','X-CSRF-Token':csrf});return json.load(op.open(r))
   try:
    csrf=req('/api/admin/login',{'password':'test-password-123456'})['csrf'];self.assertEqual(req('/api/event/admin')['eligible'],2)
    req('/api/event/prize',{'name':'測試獎','quantity':2});r=req('/api/event/draw',{'prize_id':1});self.assertEqual(len(r['winners']),2);self.assertEqual(req('/api/event/admin')['eligible'],0)
    with self.assertRaises(urllib.error.HTTPError):req('/api/event/draw',{'prize_id':1})
    req('/api/event/reset',{'confirm':True});a=req('/api/event/admin');self.assertEqual(a['eligible'],2);self.assertEqual(len(a['rounds']),1);self.assertEqual(a['cycle'],2)
    self.assertEqual(req('/api/wall')['photos'],[])
    req('/api/admin/voter',{'id':3,'action':'checkin'});self.assertEqual(req('/api/event/admin')['eligible'],3)
    req('/api/admin/voter',{'id':3,'action':'undo_checkin'});self.assertEqual(req('/api/event/admin')['eligible'],2)
    csrf=req('/api/login',{'employee_id':'EMP0','code':issued[0]['code']})['csrf']
    photo=io.BytesIO();Image.new('RGB',(400,300),'#762f3c').save(photo,'JPEG')
    req('/api/wall/upload',{'photo':base64.b64encode(photo.getvalue()).decode(),'caption':'測試照片牆'})
    self.assertEqual(req('/api/wall')['photos'],[])
    csrf=req('/api/admin/login',{'password':'test-password-123456'})['csrf']
    req('/api/event/moderate',{'id':1,'status':'approved'})
    self.assertEqual(len(req('/api/wall')['photos']),1)
    self.assertEqual(op.open(base+'/event-photo/1').status,200)
    req('/api/event/moderate',{'id':1,'status':'rejected'})
    self.assertEqual(req('/api/wall')['photos'],[])

   finally:srv.shutdown();srv.server_close()

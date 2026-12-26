import base64, concurrent.futures, http.cookiejar, importlib.util, io, json, tempfile, threading, unittest, urllib.request, urllib.error
from pathlib import Path
from PIL import Image
spec=importlib.util.spec_from_file_location('server',Path(__file__).resolve().parents[1]/'server.py');s=importlib.util.module_from_spec(spec);spec.loader.exec_module(s)
class VotingTest(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.st=s.Store(self.tmp.name)
  with self.st.transaction() as c:
   self.v=self.st.add_voter(c,'測試夥伴','E01','original')
   for n in range(3):c.execute('INSERT INTO teams(name,members,slogan,photo,status,created) VALUES(?,?,?,?,?,?)',(f'測試隊{n}','同學','心意','/assets/demo-ladies.jpg','approved',s.now()))
   c.execute("UPDATE config SET value='\"voting\"' WHERE key='phase'")
  self.http=s.App(('127.0.0.1',0),self.st,'test-admin-password-2027');self.thread=threading.Thread(target=self.http.serve_forever,daemon=True);self.thread.start();self.base='http://127.0.0.1:'+str(self.http.server_port)
 def tearDown(self):self.http.shutdown();self.http.server_close();self.tmp.cleanup()
 def client(self):return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
 def req(self,client,path,data=None,csrf=None):
  headers={'Content-Type':'application/json'}
  if csrf:headers['X-CSRF-Token']=csrf
  req=urllib.request.Request(self.base+path,data=json.dumps(data).encode() if data is not None else None,headers=headers)
  try:
   with client.open(req) as r:return r.status,json.load(r)
  except urllib.error.HTTPError as e:return e.code,json.load(e)
 def admin(self):
  c=self.client();status,r=self.req(c,'/api/admin/login',{'password':'test-admin-password-2027'});self.assertEqual(status,200);return c,r['csrf']
 def voter(self):
  c=self.client();status,r=self.req(c,'/api/login',{'employee_id':'E01','code':self.v['code']});self.assertEqual(status,200);return c,r['csrf']
 def test_employee_id_required_and_name_from_roster(self):
  for payload in [{'code':self.v['code']},{'employee_id':'WRONG','code':self.v['code']},{'employee_id':'E01','code':'wrong'}]:self.assertEqual(self.req(self.client(),'/api/login',payload)[0],401)
  client=self.client();self.assertEqual(self.req(client,'/api/login',{'employee_id':'e01','code':self.v['code']})[0],200)
  self.assertEqual(self.req(client,'/api/me')[1]['name'],'測試夥伴')
 def test_one_revision_replaces_both_votes(self):
  self.st.cast(1,[{'id':1,'quantity':1},{'id':2,'quantity':1}])
  self.st.cast(1,[{'id':2,'quantity':1},{'id':3,'quantity':1}],True)
  with self.assertRaises(s.Problem):self.st.cast(1,[{'id':1,'quantity':1},{'id':2,'quantity':1}],True)
  with self.st.connect() as c:
   self.assertEqual(c.execute('SELECT sum(quantity) FROM choices').fetchone()[0],2)
   self.assertEqual(c.execute('SELECT count(*) FROM ballots').fetchone()[0],1)
   self.assertEqual(c.execute('SELECT edits FROM voters WHERE id=1').fetchone()[0],1)
 def test_deadline_blocks_vote(self):
  with self.st.transaction() as c:c.execute('UPDATE config SET value=? WHERE key=?',(json.dumps('2000-01-08T20:00:00+08:00'),'deadline'))
  with self.assertRaises(s.Problem):self.st.cast(1,[{'id':1,'quantity':1},{'id':2,'quantity':1}])
 def test_atomic_double_submit(self):
  payload=[{'id':1,'quantity':1},{'id':2,'quantity':1}]
  def cast(_):
   try:return self.st.cast(self.v['id'],payload)
   except s.Problem as e:return e.status
  with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:res=list(pool.map(cast,range(8)))
  self.assertEqual(sum(isinstance(r,dict) for r in res),1)
  with self.st.connect() as c:
   self.assertEqual(c.execute('SELECT sum(quantity) FROM choices').fetchone()[0],2);self.assertEqual(c.execute('SELECT used FROM voters WHERE id=1').fetchone()[0],2);self.assertEqual(c.execute('SELECT count(*) FROM ballots').fetchone()[0],1)
   self.assertNotIn('voter_id',[r['name'] for r in c.execute('PRAGMA table_info(ballots)')])
 def test_reject_partial_duplicate_and_invalid_without_consumption(self):
  for choices in [[{'id':1,'quantity':1}],[{'id':1,'quantity':2}],[{'id':1,'quantity':1},{'id':1,'quantity':1}],[{'id':1,'quantity':1},{'id':99,'quantity':1}]]:
   with self.assertRaises(s.Problem):self.st.cast(1,choices)
  with self.st.connect() as c:self.assertEqual(c.execute('SELECT count(*) FROM choices').fetchone()[0],0);self.assertEqual(c.execute('SELECT used FROM voters').fetchone()[0],0)
 def test_reissue_revokes_session_and_preserves_spent_votes(self):
  voter,csrf=self.voter();admin,ac=self.admin();self.st.cast(1,[{'id':1,'quantity':1},{'id':2,'quantity':1}]);status,reissue=self.req(admin,'/api/admin/voter',{'id':1,'action':'reissue'},ac);self.assertEqual(status,200)
  self.assertEqual(self.req(voter,'/api/me')[0],401);self.assertEqual(self.req(self.client(),'/api/login',{'employee_id':'E01','code':self.v['code']})[0],401)
  new=self.client();status,r=self.req(new,'/api/login',{'employee_id':'E01','code':reissue['code']});self.assertEqual(status,200);self.assertEqual(self.req(new,'/api/me')[1]['remaining'],0);self.assertEqual(self.req(new,'/api/vote',{'choices':[{'id':1,'quantity':1},{'id':2,'quantity':1}]},r['csrf'])[0],409)
 def test_public_privacy_and_server_authorization(self):
  client=self.client();self.st.cast(1,[{'id':1,'quantity':1},{'id':2,'quantity':1}]);status,d=self.req(client,'/api/public');self.assertEqual(status,200)
  raw=json.dumps(d);self.assertNotIn('測試夥伴',raw);self.assertNotIn('E01',raw);self.assertNotIn('votes',raw);self.assertNotIn('code_hash',raw)
  self.assertEqual(self.req(client,'/api/admin')[0],401);v,csrf=self.voter();self.assertEqual(self.req(v,'/api/admin')[0],401);self.assertEqual(self.req(v,'/api/vote',{'choices':[]})[0],403)
 def test_import_atomic_and_same_name_warning(self):
  a,csrf=self.admin();status,r=self.req(a,'/api/admin/import',{'rows':[{'name':'新夥伴','employee_id':'E02'},{'name':'重複員工','employee_id':'E01'}]},csrf);self.assertEqual(status,409)
  with self.st.connect() as c:self.assertEqual(c.execute('SELECT count(*) FROM voters').fetchone()[0],1)
  self.assertEqual(self.req(a,'/api/admin/voters',{'name':'測試夥伴'},csrf)[0],409)
  status,r=self.req(a,'/api/admin/voters',{'name':'同仁B','employee_id':'E02','note':'無抽獎資格'},csrf);self.assertEqual(status,201);self.assertTrue(r['code'])
  other=self.client();status,session=self.req(other,'/api/login',{'employee_id':r['employee_id'],'code':r['code']});self.assertEqual(status,200);self.assertEqual(self.req(other,'/api/me')[1]['remaining'],2)
 def test_configuration_and_publish(self):
  a,csrf=self.admin();cfg={**s.DEFAULTS,'phase':'voting','results_public':True};self.assertEqual(self.req(a,'/api/admin/config',{'config':cfg},csrf)[0],400)
  self.st.cast(1,[{'id':1,'quantity':1},{'id':2,'quantity':1}]);cfg={**s.DEFAULTS,'phase':'voting','quota':3};self.assertEqual(self.req(a,'/api/admin/config',{'config':cfg},csrf)[0],409)
  cfg={**s.DEFAULTS,'phase':'closed','results_public':True};self.assertEqual(self.req(a,'/api/admin/config',{'config':cfg},csrf)[0],200);pub=self.req(self.client(),'/api/public')[1];self.assertEqual([t['votes'] for t in pub['teams']],[1,1,0])
 def test_upload_moderation_and_exif_removal(self):
  with self.st.transaction() as c:c.execute("UPDATE config SET value='\"submission\"' WHERE key='phase'")
  v,csrf=self.voter();out=io.BytesIO();im=Image.new('RGB',(400,300),'red');exif=Image.Exif();exif[315]='private';im.save(out,'JPEG',exif=exif)
  status,r=self.req(v,'/api/teams',{'name':'我們這一隊','members':'A、B','slogan':'同學最有型','photo':base64.b64encode(out.getvalue()).decode()},csrf);self.assertEqual(status,201)
  with self.st.connect() as c:t=c.execute('SELECT * FROM teams WHERE id=?',(r['id'],)).fetchone()
  self.assertEqual(t['status'],'pending');self.assertEqual(self.req(self.client(),'/api/public')[1]['teams'].__len__(),3)
  try:self.client().open(self.base+t['photo']);self.fail('unapproved image public')
  except urllib.error.HTTPError as e:self.assertEqual(e.code,401)
  with Image.open(self.st.media/t['photo'].split('/')[-1]) as img:self.assertFalse(img.getexif())
  a,ac=self.admin();self.assertEqual(self.req(a,'/api/admin/team',{'id':r['id'],'status':'approved'},ac)[0],200);self.assertEqual(len(self.req(self.client(),'/api/public')[1]['teams']),4)
 def test_disable_and_fewer_than_two(self):
  a,csrf=self.admin();v,vc=self.voter();self.req(a,'/api/admin/voter',{'id':1,'action':'disable'},csrf);self.assertEqual(self.req(v,'/api/me')[0],401)
  with self.assertRaises(s.Problem):self.st.cast(1,[{'id':1,'quantity':1},{'id':2,'quantity':1}])
  self.req(a,'/api/admin/voter',{'id':1,'action':'enable'},csrf)
  with self.st.transaction() as c:c.execute("UPDATE teams SET status='pending' WHERE id>1")
  with self.assertRaises(s.Problem):self.st.cast(1,[{'id':1,'quantity':1},{'id':2,'quantity':1}])
 def test_adjustable_split_same_team_rules(self):
  with self.st.transaction() as c:
   for k in ('allow_same','allow_split'):c.execute('UPDATE config SET value=? WHERE key=?',('true',k))
   c.execute("UPDATE config SET value='false' WHERE key='require_full'")
  r=self.st.cast(1,[{'id':1,'quantity':1}]);self.assertEqual(r['remaining'],1);r=self.st.cast(1,[{'id':1,'quantity':1}]);self.assertTrue(r['complete'])
if __name__=='__main__':unittest.main(verbosity=2)

"""Explicit local test fixtures, no actual voter identities or voting state changes."""
from pathlib import Path
import sys,shutil
from PIL import Image
from server import Store,now
st=Store(Path(__file__).parent/'.data/live')
examples=[('【示範】今天不加班，只加票','虛構同學：小晴、小宇、小庭','把默契穿在身上，把好心情留給今晚。'),('【示範】復古不退流行','虛構同學：阿森、小涵、小安、小琳','學院風有很多種，我們這一種剛剛好。'),('【示範】此刻最有型','虛構同學：小凱、小甯、阿哲','正好有你，正好一起出場！')]
assert len(sys.argv)==4,'Provide three generated image file paths'
with st.transaction() as c:
 c.execute("CREATE TABLE IF NOT EXISTS event_photos(id INTEGER PRIMARY KEY,photo TEXT NOT NULL,caption TEXT NOT NULL,uploader INTEGER,status TEXT DEFAULT 'pending')")
 for i,(src,(name,members,slogan)) in enumerate(zip(sys.argv[1:],examples),1):
  filename=f'demo-ai-group-{i}.jpg'
  with Image.open(src) as image:image.convert('RGB').save(st.media/filename,'JPEG',quality=94)
  if not c.execute('SELECT 1 FROM teams WHERE name=?',(name,)).fetchone():
   c.execute('INSERT INTO teams(name,members,slogan,photo,status,uploader,created) VALUES(?,?,?,?,?,NULL,?)',(name,members,slogan,'/uploads/'+filename,'approved',now()))
  caption=f'【AI示範照片 {i}】虛構人物，僅供本機測試'
  if not c.execute('SELECT 1 FROM event_photos WHERE caption=?',(caption,)).fetchone():c.execute('INSERT INTO event_photos(photo,caption,uploader,status) VALUES(?,?,NULL,?)',(filename,caption,'approved'))
 st.log(c,'加入AI示範照片','3組','照片牆與穿搭隊伍；不使用正式員工、不變更簽到或投票狀態')
print('3組AI示範隊伍與照片牆照片已加入；104人資格不變')

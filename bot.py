"""땅콩 서버 전용 하이퍼팜 알림. Python 3.12 / discord.py"""
import asyncio, json, logging, os, re, sqlite3, time
from datetime import datetime, timezone, timedelta
from pathlib import Path
import discord
from discord import app_commands, ui
from discord.ext import tasks

KST = timezone(timedelta(hours=9))
BASE = datetime(2026,12,14,13,56,30,tzinfo=KST).timestamp() - (12*1440+16*60+31)*2.5
SPAN = 28*3600
NAMES = ('♨️ 보글보글 온천','🗼 등대의 축복')
INITIAL = {'rows':{'0':['1-19 9-10 17-12 24-21','5-20 13-19 22-01']},
           'shift':{},'active':False,'daily':True,'since':0,'rev':0}
log = logging.getLogger('peanut')

def date(t):
    return datetime.fromtimestamp(t,KST)

def clock(t):
    d=date(t)
    return ('오전 ' if d.hour<12 else '오후 ')+f'{d.hour%12 or 12}:{d.minute:02d}'

def label(t):
    d=date(t)
    return f"{d.month}월 {d.day}일 ({'월화수목금토일'[d.weekday()]})"

def endtime(a,b):
    return ('다음 날 ' if date(a).date()!=date(b).date() else '')+clock(b)

def season(n):
    return ('가을','겨울','봄','여름')[n%4]

def start(s,n):
    return BASE+n*SPAN+60*sum(v for k,v in s['shift'].items() if int(k)<=n)

def current(s,t):
    n=0
    while start(s,n+1)<=t:
        n+=1
    return n

def parse(rows):
    seen=set()
    for k,row in enumerate(rows):
        for item in row.replace(',',' ').split():
            m=re.fullmatch(r'([0-9]{1,2})-([0-9]{1,2})(?::([0-9]{2}))?',item)
            if not m:
                raise ValueError('날짜-시각으로 적어줘. 예) 1-19 9-10 17-12')
            d,h,b=map(int,m.groups('0'))
            if not (1<=d<=28 and h<24 and b<60):
                raise ValueError('날짜는 1~28일, 시각은 0~23시와 0~59분이야.')
            slot=(d-1)*1440+h*60+b
            if slot in seen:
                raise ValueError(f'{d}일 {h}시 {b}분이 중복됐어.')
            seen.add(slot)
            yield k,slot
    if not seen:
        raise ValueError('한 칸 이상 입력해 줘. 기존 일정은 그대로야.')

def events(s):
    for n,rows in sorted(s['rows'].items(),key=lambda x:int(x[0])):
        base=start(s,int(n))
        for k,slot in sorted(parse(rows),key=lambda e:e[1]):
            a=base+slot*2.5
            yield a,a+(2-k)*3600,k,f'{n}/{k}/{slot}'

def board(s,t):
    groups=[]
    for a,b,k,_ in events(s):
        if b<=t:
            continue
        line='**'+NAMES[k]+'**'+('　`진행 중`' if a<=t else '')+'\n　 '+clock(a)+' - '+endtime(a,b)
        if not groups or groups[-1][0]!=label(a) or len(groups[-1][1])+len(line)>940:
            groups.append([label(a),'\u200b'])
        groups[-1][1]+=('\n' if len(groups[-1][1])==1 else '\n\n')+line
    pages=[discord.Embed(title='📅 이벤트 일정',description='\u200b',color=0xA594D8)]
    if not groups:
        pages[0].description='등록된 남은 일정이 없어요.'
    for name,val in groups:
        if len(pages[-1])+len(val)>5100 or len(pages[-1].fields)>=12:
            pages.append(discord.Embed(title='📅 이벤트 일정',description='\u200b',color=0xA594D8))
        page=pages[-1]
        if page.fields:
            prev=page.fields[-1]
            page.set_field_at(len(page.fields)-1,name=prev.name,value=prev.value+'\n\u200b',inline=False)
        page.add_field(name=name,value=val,inline=False)
    if len(pages)>1:
        for j,p in enumerate(pages):
            p.title+=f'　{j+1} / {len(pages)}'
    return pages

def due(s,t):
    if not s['active']:
        return
    for a,b,k,key in events(s):
        if s['since']<=a<=t<b:
            fresh=t-a<90
            yield key+'/start',discord.Embed(title=NAMES[k]+(' · 지금 시작했어요!' if fresh else ' · 진행 중이에요'),
                description='종료 예정　**'+endtime(a,b)+'**'+(f' ({2-k}시간 후)' if fresh else ''),
                color=(0x439F98,0xD78555)[k])
        if s['since']<=b<=t<b+300:
            yield key+'/end',discord.Embed(title=NAMES[k]+' · 종료됐어요.',description='종료 시각　**'+clock(b)+'**',color=0x82919C)
    d=date(t)
    at=d.replace(hour=21,minute=0,second=0,microsecond=0).timestamp()
    if s['daily'] and s['since']<=at<=t<at+3600:
        for j,p in enumerate(board(s,at)):
            yield f'daily/{d.date()}/{j}',p

class Store:
    def __init__(self,path):
        self.db=sqlite3.connect(path)
        self.db.execute('CREATE TABLE IF NOT EXISTS fish_config(id INTEGER PRIMARY KEY, channel INTEGER NOT NULL)')
        self.db.executescript('CREATE TABLE IF NOT EXISTS config(id INTEGER PRIMARY KEY, data TEXT); CREATE TABLE IF NOT EXISTS sent(k TEXT PRIMARY KEY);')
        self.db.execute('INSERT OR IGNORE INTO config VALUES(1,?)',(json.dumps(INITIAL),))
        self.db.commit()
    def get(self):
        return json.loads(self.db.execute('SELECT data FROM config WHERE id=1').fetchone()[0])
    def save(self,s):
        s['rev']+=1
        with self.db:
            self.db.execute('UPDATE config SET data=? WHERE id=1',(json.dumps(s),))
    def pending(self,t):
        for key,card in due(self.get(),t):
            if not self.db.execute('SELECT 1 FROM sent WHERE k=?',(key,)).fetchone():
                yield key,card
    def mark(self,key):
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO sent VALUES(?)',(key,))

async def reply(i,msg):
    await i.response.send_message(msg,ephemeral=True)

async def allowed(i,admin=True,rev=None):
    if i.guild_id!=guild.id or i.channel_id!=channel:
        await reply(i,f'알림 채널 <#{channel}>에서 사용해 줘.')
    elif admin and not i.permissions.manage_guild:
        await reply(i,'서버 관리 권한이 필요해.')
    elif rev is not None and rev!=db.get()['rev']:
        await reply(i,'설정이 바뀌었어. 사용한 명령어를 다시 실행해 줘.')
    else:
        return True
    return False

class Confirm(ui.View):
    def __init__(self,s):
        super().__init__(timeout=300)
        self.s=s
    @ui.button(label='저장',style=discord.ButtonStyle.success)
    async def save(self,i,button):
        if await allowed(i,rev=self.s['rev']):
            db.save(self.s.copy())
            self.stop()
            await i.response.edit_message(content='✅ 저장했어. 이 확인 메시지는 나만 볼 수 있어.',view=None)
    @ui.button(label='취소')
    async def cancel(self,i,button):
        self.stop()
        await i.response.edit_message(content='기존 일정을 유지했어.',embed=None,view=None)

class Edit(ui.Modal):
    def __init__(self,s,n):
        super().__init__(title=season(n)+' 일정 입력',timeout=600)
        self.s,self.n=s,n
        for k,row in enumerate(s['rows'].get(str(n),['',''])):
            self.add_item(ui.TextInput(label=NAMES[k]+' · 게임 날짜-시각',default=row,
                placeholder=INITIAL['rows']['0'][k],required=False,max_length=180,style=discord.TextStyle.paragraph))
    async def on_submit(self,i):
        s,n=self.s,self.n
        if not await allowed(i,rev=s['rev']):
            return
        rows=[c.value.strip() for c in self.children]
        try:
            count=len(list(parse(rows)))
        except ValueError as e:
            return await reply(i,str(e))
        s['rows'][str(n)]=rows
        preview=board(dict(s,rows={str(n):rows}),time.time())[0]
        preview.title='📝 '+season(n)+f' · 총 {count}건 중 남은 일정'
        await i.response.send_message('저장하면 이 계절의 두 칸을 모두 교체해. 빈 칸의 일정은 지워져.',embed=preview,view=Confirm(s),ephemeral=True)

class Panel(ui.View):
    def __init__(self,n,rev):
        super().__init__(timeout=300)
        self.rev=rev
        b=ui.Button(label=season(n+1)+' 일정 입력',style=discord.ButtonStyle.primary)
        async def edit(i):
            if await allowed(i,rev=self.rev):
                s=db.get()
                if current(s,time.time())!=n:
                    return await reply(i,'계절이 바뀌었어. /일정입력을 실행해 줘.')
                await i.response.send_modal(Edit(s,n+1))
        b.callback=edit
        self.add_item(b)

class Peanut(discord.Client):
    async def setup_hook(self):
        if self.application_id!=1581902556744122460:
            raise RuntimeError('땅콩 봇의 토큰인지 확인해 줘. 앱 ID가 달라.')
        self.add_view(PaidReceipt())
        tree.copy_global_to(guild=guild)
        await tree.sync(guild=guild)
        notify.start()
    async def on_ready(self):
        log.info('연결 완료. 알림 채널에서 /일정 실행 가능')

client=Peanut(intents=discord.Intents(guilds=True),allowed_mentions=discord.AllowedMentions.none(),
              activity=discord.Game('📅 /일정'))
tree=app_commands.CommandTree(client)

@tree.command(name='일정입력',description='나만 보는 두 칸 입력창 열기 · 기본은 다음 계절')
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(이번계절='이번 계절을 수정할 때만 True로 선택해 줘')
async def private_edit(i:discord.Interaction,이번계절:bool=False):
    if not await allowed(i):
        return
    s=db.get()
    target=current(s,time.time())+(0 if 이번계절 else 1)
    await i.response.send_modal(Edit(s,target))

@tree.command(name='일정',description='남은 이벤트 일정을 채널 전체에 공개해요')
async def schedule(i:discord.Interaction):
    if not await allowed(i,False):
        return
    s=db.get()
    t=time.time()
    pages=board(s,t)
    await i.response.send_message(embed=pages[0],ephemeral=False)
    for p in pages[1:]:
        await i.followup.send(embed=p,ephemeral=False)
    if i.permissions.manage_guild:
        status=('알림 켜짐' if s['active'] else '알림 꺼짐 · /알림시작')
        status+='   |   오후 9시 일정 '+('켜짐' if s['daily'] else '꺼짐')
        await i.followup.send(content=status,view=Panel(current(s,t),s['rev']),ephemeral=True)

def read_clock(raw):
    v=''.join(raw.split()).replace('：',':')
    m=re.fullmatch(r'(오전|오후)?([0-9]{1,2})(?::|시)?([0-9]{2})분?',v)
    if not m:
        raise ValueError('시각은 16:31 또는 오후 4시 31분처럼 적어 줘.')
    ap,h,b=m.groups()
    h,b=int(h),int(b)
    if b>59 or h>23 or (ap and not 1<=h<=12):
        raise ValueError('시각을 확인해 줘. 오전·오후를 쓰면 1~12시야.')
    if ap:
        h=h%12+(12 if ap=='오후' else 0)
    return h*60+b

def calibrate(s,game,real,now):
    # A minute-only observation uses the middle of that wall-clock minute.
    observed=now
    if real.strip():
        minute=read_clock(real)
        today=date(now).replace(hour=minute//60,minute=minute%60,second=30,microsecond=0)
        observed=min((today.timestamp()+d for d in (-86400,0,86400)),key=lambda x:abs(x-now))
        if observed>now+60:
            raise ValueError('현실 시각이 미래야. 지금 한국 시각을 확인해 줘.')
    m=re.fullmatch(r'(?:(봄|여름|가을|겨울)\s*)?(?:([0-9]{1,2})(?:\s*일\s*|\s+|\s*-\s*))?(.+)',game.strip())
    if not m:
        raise ValueError('게임 시각을 적어 줘.')
    name,day,raw=m.groups()
    if name and not day:
        raise ValueError('계절을 쓸 때는 날짜도 적어 줘. 예) 가을 13일 16:31')
    if day and not 1<=int(day)<=28:
        raise ValueError('게임 날짜는 1~28일이야.')
    minute=read_clock(raw)
    ref=current(s,observed)
    candidates=[]
    for n in range(max(0,ref-4),ref+5):
        if name and season(n)!=name:
            continue
        for d in ([int(day)] if day else range(1,29)):
            expected=start(s,n)+(d-1)*3600+minute*2.5
            candidates.append((abs(observed-expected),n,d,observed-expected))
    _,n,d,delta=min(candidates)
    key=str(n)
    offset=s['shift'].get(key,0)+delta/60
    if n and offset<=-1680:
        raise ValueError('이전 계절과 겹쳐. 게임 계절과 날짜를 확인해 줘.')
    s['shift'][key]=offset
    amount=round(abs(delta)/60)
    change=('약 '+str(amount)+'분 '+('늦춤' if delta>0 else '앞당김')) if amount else '1분 미만 조정'
    msg=(f'**{season(n)} {d}일 {minute//60:02d}:{minute%60:02d}**  ↔  {clock(observed)}\n'
         f'{season(n)}부터 이후 일정 전체 · {change}')
    if not day:
        msg+='\n날짜는 가장 가까운 날로 계산했어. 30분 이상 차이 나면 게임 날짜도 적어 줘.'
    return msg

class Calibration(ui.Modal):
    def __init__(self,s):
        super().__init__(title='게임 시계 보정',timeout=600)
        self.s=s
        self.add_item(ui.TextInput(label='게임 시간 · 점검 후에는 날짜도 입력',placeholder='가을 13일 16:31 또는 16:31',max_length=40))
        self.add_item(ui.TextInput(label='현실 현재 시간 · 비우면 제출 시각',placeholder='13:56 또는 오후 1시 56분',required=False,max_length=30))
    async def on_submit(self,i):
        s=self.s
        if not await allowed(i,rev=s['rev']):
            return
        t=time.time()
        try:
            msg=calibrate(s,self.children[0].value,self.children[1].value,t)
        except ValueError as e:
            return await reply(i,str(e))
        await i.response.send_message(msg,embed=board(s,t)[0],view=Confirm(s),ephemeral=True)

@tree.command(name='보정',description='게임 시간과 현실 현재 시간으로 일정을 맞춰요')
@app_commands.default_permissions(manage_guild=True)
async def shift(i:discord.Interaction):
    if await allowed(i):
        await i.response.send_modal(Calibration(db.get()))

@tree.command(name='알림시작',description='이 채널에 테스트 카드 한 장을 보내고 자동 알림 켜기')
@app_commands.default_permissions(manage_guild=True)
async def enable(i:discord.Interaction):
    if not await allowed(i):
        return
    if db.get()['active']:
        return await reply(i,'이미 켜져 있어.')
    await i.response.defer(ephemeral=True)
    try:
        msg=await i.channel.send(embed=discord.Embed(title='🔔 땅콩 · 연결 테스트',description='이벤트 알림 채널을 확인했어요.',color=0x439F98))
        if not msg.embeds:
            return await i.followup.send('링크 첨부 권한을 확인해 줘.',ephemeral=True)
    except discord.HTTPException as e:
        return await i.followup.send(f'전송 실패 · HTTP {e.status} · {e.code} / 알림은 꺼져 있어.',ephemeral=True)
    s=db.get()
    s.update(active=True,since=time.time())
    db.save(s)
    await i.followup.send('자동 알림을 켰어. 지금부터 발생하는 시작·종료를 알려줄게.',ephemeral=True)

@tree.command(name='알림중지',description='일정은 보관하고 모든 자동 알림 끄기')
@app_commands.default_permissions(manage_guild=True)
async def disable(i:discord.Interaction):
    if await allowed(i):
        s=db.get()
        s['active']=False
        db.save(s)
        await reply(i,'자동 알림을 껐어.')

@tree.command(name='저녁공지',description='매일 오후 9시 일정 카드만 켜거나 끄기')
@app_commands.default_permissions(manage_guild=True)
async def daily(i:discord.Interaction,켜기:bool):
    if await allowed(i):
        s=db.get()
        s['daily']=켜기
        db.save(s)
        await reply(i,'오후 9시 일정 '+('켜짐' if 켜기 else '꺼짐')+(' · 자동 알림은 꺼져 있어.' if not s['active'] else ''))

# https://hyperf.kr/dex/prices · 해달이 상점 2026-12-14
FISH_KIND={'미꾸라지': '일반', '붕어': '일반', '블루길': '일반', '은어': '일반', '피라미': '일반', '고등어': '일반', '꽁치': '일반', '멸치': '일반', '정어리': '일반', '빙어': '일반', '농어': '일반', '대구': '일반', '숭어': '일반', '전갱이': '일반', '무지개송어': '일반', '잉어': '일반', '큰입배스': '일반', '송사리': '일반', '제브라다니오': '일반', '틸라피아': '일반', '메기': '일반', '흰동가리': '일반', '달빛 해파리': '일반', '참돔': '일반', '갈치': '일반', '참치': '일반', '비단잉어': '고급', '블루탱': '고급', '쏠배감펭': '고급', '네온테트라': '고급', '천사어': '고급', '쏘가리': '고급', '디스커스': '고급', '다금바리': '고급', '로열그라마': '고급', '만다린피시': '고급', '황제천사어': '고급', '금태': '고급', '만새기': '고급', '천국어': '고급', '철갑상어': '고급', '황금송어': '고급'}
FISH_BASE={'일반':460,'고급':590}
STAR_TENTHS={'별없음':3,'빈별':10,'은별':20,'금별':60,'이리듐별':400}
def receipt(rows,issuer):
    groups={}
    total=0
    for _,name,star,_,qty,unit in rows:
        amount=qty*unit
        total+=amount
        groups.setdefault(name,[]).append((star,qty,amount))
    def padded(n,width):
        space='\u2007'*(width-len(str(n)))+'\u2008'*((width-1)//3-(len(str(n))-1)//3)
        return space+f'{n:,}'
    blocks=[]
    for name,entries in groups.items():
        sw=max(len(star) for star,_,_ in entries)
        qw=max(len(str(q)) for _,q,_ in entries)
        aw=max(len(str(a)) for _,_,a in entries)
        lines=[f'{star.ljust(sw,"　")}　{padded(q,qw)} 마리　·　{padded(a,aw)} 골드'
               for star,q,a in entries]
        blocks.append('**'+name+'**\n\n'+'\n'.join(lines))
    blocks.append(f'**정산 금액　{total:,} 골드**')
    body='\u200b\n'+'\n\n'.join(blocks)+'\n\u200b'
    if len(body)>4000:
        raise ValueError('영수증이 너무 길어. 두 장으로 나눠서 발행해 줘.')
    card=discord.Embed(title='🧾 물고기',description=body,color=0x87CEEB)
    issued=time.time()
    card.set_footer(text=f'발행자 {issuer}  ·  해달이 상점 기준  ·  {label(issued)} {clock(issued)}')
    return card

def fish_channel():
    return db.db.execute('SELECT channel FROM fish_config WHERE id=1').fetchone()

async def fish_ok(i):
    config=fish_channel()
    if i.guild_id!=guild.id or i.channel_id==channel:
        await reply(i,'이벤트 알림 채널에서는 정산할 수 없어.')
    elif not config:
        await reply(i,'서버 관리자가 정산할 채널에서 /정산채널을 한 번 실행해 줘.')
    elif i.channel_id!=config[0]:
        await reply(i,'지정된 물고기 정산 채널에서만 사용할 수 있어.')
    elif not i.permissions.send_messages:
        await reply(i,'이 채널에 메시지를 보낼 수 있어야 해.')
    elif not i.app_permissions.send_messages or not i.app_permissions.embed_links:
        await reply(i,'봇에 메시지 보내기와 링크 첨부 권한을 허용해 줘.')
    else:
        return True
    return False

@tree.command(name='정산채널',description='현재 채널을 물고기 영수증 전용으로 지정해요')
@app_commands.default_permissions(manage_guild=True)
async def set_fish_channel(i:discord.Interaction):
    if i.guild_id!=guild.id or not i.permissions.manage_guild:
        return await reply(i,'서버 관리 권한이 필요해.')
    if i.channel_id==channel or not isinstance(i.channel,discord.TextChannel):
        return await reply(i,'이벤트 알림 채널과 다른 일반 텍스트 채널에서 실행해 줘.')
    if not (i.app_permissions.view_channel and i.app_permissions.send_messages and i.app_permissions.embed_links):
        return await reply(i,'봇의 채널 보기, 메시지 보내기, 링크 첨부를 허용해 줘.')
    with db.db:
        db.db.execute('INSERT OR REPLACE INTO fish_config VALUES(1,?)',(i.channel_id,))
    await reply(i,'이 채널에서 누구나 /정산으로 영수증을 발행할 수 있어. 이벤트 알림 채널은 그대로야.')

import io,base64,zlib
from PIL import Image,UnidentifiedImageError
ICON_REF,STAR_REF=json.loads(zlib.decompress(base64.b64decode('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')))
# 이리듐별의 5×5 색상 표본. 어종 영역은 제외한다.
STAR_REF['이리듐별']=[(255, 217, 156), (251, 216, 150), (214, 106, 199), (252, 215, 164), (252, 221, 143), (205, 93, 238), (227, 137, 242), (252, 184, 252), (222, 155, 242), (215, 101, 214), (194, 50, 222), (231, 88, 241), (244, 154, 241), (208, 97, 232), (174, 47, 211), (225, 83, 242), (225, 87, 248), (189, 32, 197), (227, 87, 246), (219, 91, 244), (189, 36, 219), (191, 37, 226), (255, 200, 199), (191, 39, 220), (182, 41, 209)]
# 메이플스토리 Light (주)넥슨코리아 https://maplestory.nexon.com/Media/Font
# 26.3 리소스팩 size=9, oversample=6, shift=[0,-0.5]. 숫자 비교용 비트맵만 사용.
MAPLE_DIGITS = {
    '0':[[256, 4064, 8184, 15420, 30750, 28686, 57350, 57351, 57351, 57351, 57351, 57351, 57351, 57351, 61447, 28686, 30750, 15420, 8184, 4080, 384], [4064, 8184, 14396, 12300, 28686, 24582, 24582, 57351, 57351, 57351, 57351, 57351, 24583, 24582, 28686, 12302, 15388, 8184, 2032], [1984, 8176, 16376, 14364, 28686, 28686, 57351, 57351, 57351, 57351, 57351, 57351, 57351, 57351, 28686, 28686, 14364, 16380, 4088, 2016], [896, 4080, 15480, 14364, 28686, 24582, 24582, 57351, 57351, 57351, 57351, 57351, 57351, 24582, 24582, 28686, 14364, 7736, 4080, 960]],
    '1':[[384, 992, 1008, 1020, 958, 911, 898, 896, 896, 896, 896, 896, 896, 896, 896, 896, 896, 896, 896, 896, 256], [480, 504, 508, 463, 455, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448], [480, 496, 508, 510, 463, 451, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448], [192, 496, 508, 478, 463, 451, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448, 448, 192]],
    '2':[[992, 4088, 8188, 15390, 14351, 14343, 14339, 14336, 14336, 7168, 3584, 1792, 960, 480, 240, 120, 60, 16382, 16382, 4094], [448, 4088, 8188, 15374, 14343, 12295, 12291, 14336, 6144, 7168, 3584, 1792, 896, 448, 240, 120, 28, 16286, 16382, 1020], [4080, 8188, 15934, 14351, 14343, 14343, 14339, 14336, 7168, 7680, 3840, 1920, 960, 480, 112, 60, 15902, 16382, 8190, 124], [2032, 8188, 7198, 14350, 12295, 12291, 12291, 14336, 7168, 3584, 3584, 1920, 448, 224, 112, 56, 4124, 16382, 8190]],
    '3':[[1008, 4092, 8190, 15375, 14343, 28679, 12288, 14336, 15360, 8064, 2040, 4088, 7680, 14336, 14336, 14342, 14350, 15390, 8188, 2040, 128], [480, 4092, 7742, 14350, 14343, 12291, 12288, 14336, 7168, 7680, 2032, 4080, 7168, 14336, 12288, 12294, 14342, 7198, 4092, 2032], [192, 4088, 8190, 15390, 14351, 14343, 28674, 14336, 14336, 7680, 4080, 4088, 8176, 15360, 14336, 14338, 14343, 14350, 8062, 4092, 1008], [2040, 8188, 7198, 14343, 12295, 12288, 12288, 14336, 7168, 4080, 2032, 7936, 14336, 14336, 12288, 12294, 14350, 7740, 4088, 480]],
    '4':[[3590, 3590, 3590, 3590, 3590, 3591, 3591, 3591, 3591, 3591, 3591, 3591, 65535, 65534, 32764, 3584, 3584, 3584, 3584, 3584, 1024], [1538, 1795, 1795, 1795, 1795, 1795, 1795, 1795, 1795, 1795, 1795, 1795, 32515, 32767, 2046, 1792, 1792, 1792, 1792, 1792], [1024, 3590, 3590, 3590, 3590, 3590, 3591, 3591, 3591, 3591, 3591, 3591, 3591, 65534, 65534, 3584, 3584, 3584, 3584, 3584, 3584], [1539, 1795, 1795, 1795, 1795, 1795, 1795, 1795, 1795, 1795, 1795, 1795, 32767, 32767, 1792, 1792, 1792, 1792, 1792, 768]],
    '5':[[8190, 8191, 15, 7, 7, 7, 7, 7, 2039, 4095, 7711, 7174, 7168, 7168, 7168, 7174, 7175, 3614, 4094, 1016, 64], [4095, 4095, 3, 3, 3, 3, 3, 3, 1011, 2047, 1799, 3587, 3072, 3072, 3072, 3585, 3587, 1799, 1022, 508], [8190, 8191, 8191, 7, 7, 7, 7, 7, 999, 4095, 4095, 7183, 7170, 7168, 7168, 7168, 7174, 7694, 4094, 2044, 496], [4095, 4095, 3, 3, 3, 3, 3, 227, 1019, 1951, 3587, 3584, 3072, 3072, 3072, 3587, 1543, 1935, 1022, 240]],
    '6':[[96, 112, 120, 56, 60, 28, 14, 2030, 8190, 8191, 15375, 14343, 14343, 14343, 14343, 14343, 15374, 8190, 4092, 1008], [32, 112, 56, 56, 28, 28, 12, 974, 4094, 7742, 14351, 14343, 12295, 12295, 12295, 14342, 7182, 7708, 2040, 480], [112, 112, 56, 60, 28, 30, 270, 4094, 8191, 15391, 14351, 14343, 14343, 14343, 14343, 15374, 7710, 4092, 2040, 192], [96, 112, 56, 56, 28, 12, 14, 4078, 8190, 7183, 14343, 12295, 12295, 12295, 14343, 6150, 7182, 4092, 2040]],
    '7':[[4095, 4095, 3584, 3584, 3584, 3584, 3584, 3584, 3584, 1792, 1792, 1792, 1792, 1792, 1792, 1792, 896, 896, 896, 256], [4095, 4095, 3584, 3584, 3584, 3584, 3584, 1536, 1536, 1536, 1536, 1792, 1792, 1792, 768, 768, 768, 768, 896, 256], [4094, 4095, 4095, 3584, 3584, 3584, 3584, 3584, 3584, 1792, 1792, 1792, 1792, 1792, 1792, 1792, 768, 896, 896, 896], [4095, 4094, 3584, 3584, 3584, 3584, 1536, 1536, 1536, 1536, 1792, 1792, 1792, 768, 768, 768, 768, 768, 768]],
    '8':[[2032, 8188, 16254, 30734, 28679, 28679, 28679, 28679, 30734, 16254, 8188, 8184, 15388, 14350, 28686, 28678, 30734, 15390, 8188, 4088, 384], [992, 8184, 15420, 12302, 28679, 24583, 24583, 28679, 14350, 15934, 4088, 4088, 14364, 12302, 28678, 28678, 12294, 14350, 8188, 4080], [384, 4088, 16380, 15390, 28687, 28679, 28679, 28679, 28687, 15390, 16380, 4088, 8188, 14366, 28686, 28678, 28686, 14350, 16254, 8188, 2032], [4080, 8188, 14350, 28678, 24583, 24583, 28679, 28678, 14366, 8188, 4088, 7740, 14348, 12294, 28678, 12294, 14350, 15420, 4088, 992]],
    '9':[[1008, 4088, 8060, 7182, 14351, 14343, 14343, 14343, 14343, 15375, 15902, 16382, 15356, 15456, 7168, 7168, 7168, 3584, 3584, 1024], [480, 2040, 3644, 7182, 14342, 12295, 12295, 12295, 14343, 14342, 15374, 16380, 6648, 6144, 7168, 7168, 3072, 3072, 3584, 1024], [128, 2040, 4092, 7710, 15374, 14343, 14343, 14343, 14343, 14343, 15375, 16382, 16380, 14840, 7168, 7168, 7168, 7168, 3584, 3584], [2032, 4092, 7196, 6158, 14342, 12295, 12295, 12295, 14343, 15374, 15902, 15356, 6384, 6144, 7168, 7168, 3072, 3072, 3584]],
}
# Pack the white ink into one integer with a 56-bit stride for fast comparisons.
def maple_templates():
    for digit,variants in MAPLE_DIGITS.items():
        for rows in variants:
            width=max(rows).bit_length()
            bits=sum(row<<(56*i) for i,row in enumerate(rows))
            yield digit,width,bits

GLYPHS=tuple(maple_templates())
COLUMN=sum(1<<(56*i) for i in range(27))

def read_number(img,x,y,k):
    pixels=img.load()
    ink=0
    for j in range(27):
        py=y+round((25+j)*k/3)
        for i in range(51):
            rgb=pixels[x+round(i*k/3),py]
            if min(rgb)>=(175 if k==2 else 205) and max(rgb)-min(rgb)<50:
                ink|=1<<(56*j+i)
    digits=''
    right=49
    for pos in range(3):
        if right<7:break
        remaining=ink & (COLUMN*((1<<right)-1))
        if remaining.bit_count()<35:break
        best={}
        for digit,width,shape in GLYPHS:
            for end in range(max(width-(5 if pos==2 else 0),right-4),right+2):
                left=end-width
                clip=max(0,-left)
                left=max(0,left)
                window=COLUMN*(((1<<(width-clip))-1)<<left)
                patch=ink & window
                target=((shape>>clip)<<left) & window
                visible=target.bit_count()
                area=(ink & (COLUMN*((1<<end)-1))).bit_count() if pos==2 else patch.bit_count()
                if area<visible*.45:continue
                for top in range(1,6):
                    overlap=(patch & (target<<(56*top))).bit_count()
                    cost=1-2*overlap/(visible+area)
                    if digit not in best or cost<best[digit][0]:
                        best[digit]=(cost,left)
        ranked=sorted((cost,d,left) for d,(cost,left) in best.items())
        if not ranked or ranked[0][0]>.36:
            if sum(bool(remaining & (((1<<right)-1)<<(56*j))) for j in range(17,24))>=5:return None
            break
        cost,digit,left=ranked[0]
        if len(ranked)>1 and ranked[1][0]-cost<.018:return None
        digits=digit+digits
        right=left-1
    return int(digits) if digits and not digits.startswith('0') else None

def find_grid(img):
    # Detect the six-by-nine chest grid by its regularly spaced golden seams.
    from PIL import ImageChops
    w,h=img.size
    red,green,blue=img.split()
    def band(ch,lo,hi):
        return ch.point([int(lo<=v<=hi) for v in range(256)])
    mask=ImageChops.darker(band(red,200,231),ImageChops.darker(band(green,161,191),band(blue,85,124)))
    def projection(im):
        raw=im.tobytes()
        return [sum(raw[i:i+im.width]) for i in range(0,len(raw),im.width)]
    xs=projection(mask.transpose(Image.Transpose.TRANSPOSE))
    ys=projection(mask)
    def peaks(v,n,k,cross):
        candidates=[]
        for p in range(k,len(v)-(18*n-2)*k+1):
            if v[p-1]<cross*k*6:continue
            edges=[p+j*18*k for j in range(n)]
            val=sum(min(1,max(0,(v[i-1]-v[i])/(cross*k*12))) for i in edges)
            if val>=n*.48:candidates.append((val/n,p))
        return sorted(candidates,reverse=True)[:6]
    found=[]
    px=mask.load()
    for k in range(2,7):
        if w<162*k or h<108*k:continue
        for sx,x in peaks(xs,9,k,6):
            for sy,y in peaks(ys,6,k,9):
                count=sum(px[x+c*18*k-1,y+r*18*k+6*k]+px[x+c*18*k+6*k,y+r*18*k-1] for r in range(6) for c in range(9))
                if count>=60:found.append((count+sx+sy,k,x,y))
    if not found:raise ValueError('큰 상자 9열 6행이 모두 보이게 올려 줘.')
    _,k,x,y=max(found)
    return x,y,k

def scan_chest(data):
    with Image.open(io.BytesIO(data),formats=['PNG','JPEG','WEBP']) as source:
        if source.width*source.height>10000000 or getattr(source,'is_animated',False):
            raise ValueError('정지 화면 원본 한 장을 올려 줘.')
        img=source.convert('RGB')
    x0,y0,k=find_grid(img)
    cart={}
    skipped=[]
    for r in range(6):
        for c in range(9):
            x,y=x0+18*k*c,y0+18*k*r
            v=[img.getpixel((x+i*k+k//2,y+j*k+k//2)) for j in range(16) for i in range(16)]
            if sum(max(t)-min(t)>20 and min(t)<110 or max(t)<160 for t in v)<5:continue
            def dist(ref):
                # Compare brightness and colour to distinguish similarly shaped fish.
                return sum(abs(sum(v[i][:2])-sum(ref[i][:2]))+2*abs((v[i][1]-v[i][2])-(ref[i][1]-ref[i][2]))
                           for i in range(256) if (i%16>=6 or i//16>=6) and (i%16<5 or i//16<9))/429
            ranked=sorted((dist(ref),n) for n,ref in ICON_REF.items())
            score1,n=ranked[0]
            stars=[v[j*16+i] for j in range(5) for i in range(5)]
            sc,grade=min((sum(abs(a-b) for p,q in zip(stars,ref) for a,b in zip(p,q))/75,g) for g,ref in STAR_REF.items())
            qty=read_number(img,x,y,k)
            if score1>30 or ranked[1][0]-score1<5 or sc>29 or not qty:
                skipped.append(f'{r+1}행 {c+1}열')
                continue
            group=cart.setdefault(n,{})
            group[grade]=group.get(grade,0)+qty
    return cart,skipped

FISH_LIST=sorted(n for n in FISH_KIND if FISH_KIND[n]=='일반')
GROUPS=[('일반',FISH_LIST[:13]),('일반',FISH_LIST[13:]),('고급',sorted(n for n in FISH_KIND if FISH_KIND[n]=='고급'))]
STARS=['빈별','은별','금별','이리듐별','별없음']
def price_rows(cart):
    rows=[]
    for n,counts in cart.items():
        kind=FISH_KIND.get(n,n[:2])
        for g in STARS:
            if counts.get(g):
                rows.append((kind,n,g,False,counts[g],FISH_BASE[kind]*STAR_TENTHS[g]//10))
    return rows

class Counts(ui.Modal):
    def __init__(self,panel,n):
        super().__init__(title=n+' · 수량 수정',timeout=480)
        self.panel,self.n,self.rev=panel,n,panel.rev
        kind=FISH_KIND.get(n,n[:2])
        for g in STARS:
            price=FISH_BASE[kind]*STAR_TENTHS[g]//10
            old=panel.cart.get(n,{}).get(g)
            self.add_item(ui.TextInput(label=f'{g} · 마리당 {price:,}골드',default=str(old) if old else '',
                placeholder='0',required=False,max_length=9))
    async def on_submit(self,i):
        p=self.panel
        if not await p.interaction_check(i):
            return
        if p.rev!=self.rev or p.closed:
            return await reply(i,'이전 창이야. 최신 정산 화면에서 다시 선택해 줘.')
        counts={}
        for g,c in zip(STARS,self.children):
            value=c.value.strip() or '0'
            if not re.fullmatch(r'(?:[0-9]{1,7}|[0-9]{1,3}(?:,[0-9]{3}){1,2})',value):
                return await reply(i,g+' 칸에 수량을 숫자로만 적어 줘.')
            if int(value.replace(',','')):
                counts[g]=int(value.replace(',',''))
        cart=dict(p.cart)
        if counts:cart[self.n]=counts
        else:cart.pop(self.n,None)
        if cart:
            try:receipt(price_rows(cart),i.user.display_name)
            except ValueError as e:return await reply(i,str(e))
        p.cart=cart
        await p.refresh(i)

def role_issue(i,role):
    if not isinstance(role,discord.Role) or role.guild.id!=i.guild_id or role.is_default():
        return '서버의 일반 역할을 선택해 줘. @everyone은 사용할 수 없어.'
    current=i.guild.get_role(role.id)
    if current is None:
        return '삭제된 역할이야. 다른 역할로 다시 시작해 줘.'
    if not current.mentionable and not (i.permissions.mention_everyone and i.app_permissions.mention_everyone):
        return '이 역할은 멘션이 제한돼 있어. 멘션 가능한 역할을 선택해 줘.'
    if not i.channel.permissions_for(current).view_channel:
        return '이 채널을 볼 수 있는 역할을 선택해 줘.'
    return None

class PaidReceipt(ui.View):
    """The original bot message identifies the recipient even after a restart."""
    busy=set()
    def __init__(self):
        super().__init__(timeout=None)

    @ui.button(label='정산 완료',emoji='✅',style=discord.ButtonStyle.success,custom_id='peanut:receipt:paid:1')
    async def paid(self,i,button):
        m=i.message
        if (i.guild_id!=guild.id or not m or m.author.id!=i.application_id
                or len(m.embeds)!=1 or m.embeds[0].title not in ('🧾 물고기','🐟 물고기','🧾 물고기 정산 영수증')
                or (m.embeds[0].footer.text or '').startswith(('✅ 정산 완료','✅ 결제 완료'))):
            return await reply(i,'처리할 수 없는 영수증이야.')
        role=re.fullmatch(r'<@&([0-9]+)>(?: 님의 영수증)?',m.content)
        if role:
            rid=int(role[1])
            if rid==i.guild_id or not any(r.id==rid for r in i.user.roles):
                return await reply(i,'태그된 역할을 가진 사람만 정산 완료를 누를 수 있어.')
        else:
            target=re.fullmatch(r'<@!?([0-9]+)>(?: 님의 영수증| 님 물고기 사세요| 님의 물고기 정산 내역이에요\.)?',m.content)
            if not target or int(target[1])!=i.user.id:
                return await reply(i,'영수증에 태그된 사람만 정산 완료를 누를 수 있어.')
        if m.id in self.busy:
            return await reply(i,'이미 처리 중이야.')
        self.busy.add(m.id)
        try:
            card=m.embeds[0].copy()
            card.title='🧾 물고기'
            if card.description:
                card.description=card.description.replace('결제 금액','정산 금액')
            card.colour=0x87CEEB
            t=time.time()
            original=card.footer.text
            status=f'✅ 정산 완료 · {label(t)} {clock(t)}'
            if role:
                status+=' · '+i.user.display_name
            card.set_footer(text=status+'\n'+original if original else status)
            await i.response.edit_message(embed=card,view=None,allowed_mentions=discord.AllowedMentions.none())
        finally:
            self.busy.discard(m.id)

class FishPanel(ui.View):
    def __init__(self,owner,target,cart=None,note=''):
        super().__init__(timeout=600)
        self.owner,self.target=owner,target
        self.cart=cart or {}
        self.note=note
        self.rev=0
        self.closed=False
        self.preview=False
        self.build()
    async def interaction_check(self,i):
        if self.closed or i.user.id!=self.owner:
            await reply(i,'이미 처리했거나 다른 사람이 작성한 영수증이야.')
            return False
        return await fish_ok(i)
    def build(self):
        self.clear_items()
        if not self.preview:
            for j,(kind,names) in enumerate(GROUPS):
                opts=[discord.SelectOption(label=n,value=n,description='수량 수정' if n in self.cart else None) for n in names]
                if j!=1:
                    opts.insert(0,discord.SelectOption(label=kind+' 어종 · 이름 없이 합산',value=kind+' 어종'))
                sel=ui.Select(row=j,placeholder=f'{kind} · {names[0]} - {names[-1]}',options=opts)
                async def choose(i,menu=sel):
                    await i.response.send_modal(Counts(self,menu.values[0]))
                sel.callback=choose
                self.add_item(sel)
        def btn(label,cb,style=discord.ButtonStyle.secondary,disabled=False):
            button=ui.Button(label=label,style=style,row=3 if not self.preview else 0,disabled=disabled)
            button.callback=cb
            self.add_item(button)
        if self.preview:
            btn('영수증 발행',self.publish,discord.ButtonStyle.success)
            btn('수정',self.back)
        else:
            btn('미리보기',self.review,discord.ButtonStyle.primary,not self.cart)
            btn('전체 비우기',self.reset,disabled=not self.cart)
        btn('취소',self.cancel)
    def render(self,issuer):
        head=self.target.mention
        if self.note:head+='\n'+self.note
        if self.preview:
            head+='\n**수량과 등급을 확인해 줘. 발행하면 이 역할 전체에 멘션이 가고 한 명만 정산 완료를 누르면 돼.**'
        else:
            head+='\n어종을 고르고 별 등급별 수량만 적어 줘. 같은 어종을 다시 고르면 수정할 수 있어.'
            head+='\n전부 비우면 해당 어종 삭제 · 합산과 개별 항목은 더해져.'
        if self.cart:
            card=receipt(price_rows(self.cart),issuer)
            if not self.preview:card.title='🧺 정산 목록'
        else:
            card=None
        return dict(content=head,embed=card,view=self,allowed_mentions=discord.AllowedMentions.none())
    async def refresh(self,i):
        self.rev+=1
        self.build()
        await i.response.edit_message(**self.render(i.user.display_name))
    async def reset(self,i):
        self.cart={}
        self.note=''
        await self.refresh(i)
    async def review(self,i):
        if not self.cart:return await reply(i,'물고기를 먼저 선택해 줘.')
        self.preview=True
        await self.refresh(i)
    async def back(self,i):
        self.preview=False
        await self.refresh(i)
    async def cancel(self,i):
        self.closed=True
        self.stop()
        await i.response.edit_message(content='취소했어.',embed=None,view=None)
    async def publish(self,i):
        if self.closed or not self.preview or not self.cart:return
        error=role_issue(i,self.target)
        if error:return await reply(i,error)
        self.closed=True
        self.stop()
        await i.response.defer()
        try:
            msg=await i.channel.send(content=self.target.mention,
                embed=receipt(price_rows(self.cart),i.user.display_name),view=PaidReceipt(),
                allowed_mentions=discord.AllowedMentions(everyone=False,roles=[self.target],users=False,replied_user=False))
        except (discord.HTTPException,OSError,asyncio.TimeoutError):
            return await i.edit_original_response(content='전송을 확인하지 못했어. 다시 발행하기 전에 채널을 확인해 줘.',view=None)
        await i.edit_original_response(content=f'✅ [영수증 확인]({msg.jump_url})',view=None,embed=None)

scan_lock=asyncio.Semaphore(1)

@tree.command(name='정산',description='어종을 고르거나 큰 상자 스크린샷으로 영수증을 만들어요')
@app_commands.describe(대상='영수증을 받을 역할',스샷='선택 · 월척을 뺀 큰 상자 9열 6행이 보이는 사진')
async def settle(i:discord.Interaction,대상:discord.Role,스샷:discord.Attachment=None):
    if not await fish_ok(i):
        return
    error=role_issue(i,대상)
    if error:return await reply(i,error)
    if 스샷 is None:
        panel=FishPanel(i.user.id,대상)
        return await i.response.send_message(ephemeral=True,**panel.render(i.user.display_name))
    await i.response.defer(ephemeral=True,thinking=True)
    cart={}
    try:
        if 스샷.size>12*1024*1024:raise ValueError('12MB 이하의 사진을 사용해 줘.')
        async with scan_lock:
            data=await 스샷.read()
            cart,miss=await asyncio.to_thread(scan_chest,data)
        note='큰 상자 자동 인식 · 월척은 미리 빼고, 누락되거나 틀린 수량은 직접 고쳐 줘.'
        if not cart:note='자동으로 읽은 항목이 없어. 아래에서 직접 선택해 줘.'
        if miss:note+=f'\n⚠️ 미반영 {len(miss)}칸 · '+', '.join(miss[:12])+(' 외' if len(miss)>12 else '')
        if cart:receipt(price_rows(cart),i.user.display_name)
    except (ValueError,discord.HTTPException,OSError,Image.DecompressionBombError,SyntaxError,IndexError):
        cart={}
        note='스샷을 읽지 못했어. 큰 상자 9열 6행이 보이는 사진으로 다시 하거나 아래에서 직접 선택해 줘.'
    panel=FishPanel(i.user.id,대상,cart,note)
    await i.edit_original_response(**panel.render(i.user.display_name))


@tasks.loop(seconds=10)
async def notify():
    await client.wait_until_ready()
    try:
        for key,card in db.pending(time.time()):
            dest=client.get_channel(channel) or await client.fetch_channel(channel)
            if getattr(dest,'guild',None) is None or dest.guild.id!=guild.id:
                raise RuntimeError('채널 링크의 서버가 달라.')
            if not db.get()['active']:
                break
            await dest.send(embed=card)
            db.mark(key)
    except discord.HTTPException as e:
        log.error('전송 실패 HTTP %s / Discord %s',e.status,e.code)
        if e.status in (401,403,404):
            s=db.get()
            s['active']=False
            db.save(s)
            log.error('자동 전송 중지. 원인 해결 후 /알림시작')
        else:
            await asyncio.sleep(60)
    except Exception:
        log.exception('예약 처리 오류')
        await asyncio.sleep(60)

if __name__=='__main__':
    logging.basicConfig(level=logging.INFO)
    token=os.getenv('DISCORD_TOKEN','').strip()
    link=re.fullmatch(r'https://(?:(?:canary|ptb|www)\.)?discord\.com/channels/(\d{15,22})/(\d{15,22})/?',os.getenv('CHANNEL_LINK','').strip())
    if not token or not link:
        raise SystemExit('DISCORD_TOKEN과 CHANNEL_LINK(일반 채널 링크 전체)를 설정해 줘.')
    guild=discord.Object(id=int(link[1]))
    channel=int(link[2])
    if os.getenv('RAILWAY_PROJECT_ID') and not os.getenv('RAILWAY_VOLUME_MOUNT_PATH'):
        raise SystemExit('일정 저장용 Volume을 /data에 연결해 줘.')
    folder=Path(os.getenv('RAILWAY_VOLUME_MOUNT_PATH') or os.getenv('DATA_DIR','data'))
    folder.mkdir(exist_ok=True,parents=True)
    db=Store(folder/f'{guild.id}.sqlite')
    client.run(token,log_handler=None)

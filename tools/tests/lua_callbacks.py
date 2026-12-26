"""在同一个 Lua 5.3 VM 模拟 Unity 宿主，逐个注册并调用 3060 和 3010 的回调。"""
from pathlib import Path
import json
import sys

root = Path(__file__).resolve().parents[2]
w = root.parents[2]
if sys.version_info[:2] == (3, 12) and (w / "private/lua312").is_dir():
    sys.path.append(str(w / "private/lua312"))
from lupa.lua53 import LuaRuntime

source = (root / "docs/patches/connection_3060.lua").read_bytes()
assert b"RequestAttendanceInfoHandle" not in source
lua = LuaRuntime()
assert lua.eval("_VERSION") == "Lua 5.3"
host = """
hooks, called, collisions, errors = {}, {}, {}, {}
local function record(msg)
 if msg:find("failed") or msg:find("error") then errors[#errors+1]=msg end
end
local function register(cls,k,f)
 local name=cls.name.."."..k
 if f and hooks[name] then
  collisions[#collisions+1]=name
  error("duplicate "..name)
 end
 -- Skip 等四个原生回调会暂时解挂、完毕后复装。
 if not f then assert(hooks[name]) hooks[name]=nil return end
 hooks[name]=function(...)
  called[name]=(called[name] or 0)+1
  return f(...)
 end
end
package.preload['xlua.util']=function() return {hotfix_ex=register} end
xlua={private_accessible=function(c) assert(c) end,hotfix=register}
local stdout=print
function print(s) record(s) stdout(s) end
function typeof(t) return t end
function container()
 return {Count=0,Add=function(self,x) assert(not self[x.id]) self[x.id]=x self.Count=self.Count+1 end,
 GetDataById=function(self,id) return self[id] end,ContainsKey=function(self,id)return self[id]~=nil end}
end
function row(t)
 t.Contains=function(self,k) return self[k]~=nil end
 t.GetValue=function(self,k)
  if type(self[k])=='table' then return self[k] end
  return {Int=self[k],String=tostring(self[k])}
 end
 return t
end
local function progress(path,msg)
 assert(path=="mock/gf_progress_190314.log")
 record(msg)
end
refreshed,updates=0,0
CS={Request={},ConnectionController={name='ConnectionController',
 EnqueueAndRequest=function(req) return req end,ReLogin=function() return 53 end},
 CommonSceneManagerController={instance={needResetBuildScene=true}},
 RequestHomeData={name='RequestHomeData'},RequestGiveGiftToGun={name='RequestGiveGiftToGun'},
 RequestStartAutoMission={name='RequestStartAutoMission'},MallGood={name='MallGood'},
 DeploymentController={name='DeploymentController'},DeploymentSpotController={},Belong={enemy=2},
 DeploymentBackgroundController={Instance={listSpot=container()}},
 CommonGuideController={name='CommonGuideController'},GuideManagerController={name='GuideManagerController'},
 GuideType={isHomeToFormation=4,isFormation=5,isFormationBuildTeam=6,isGoHome=38,
 isHomeToFormation2=7,isFormation2Type1=8,isFormation2Type2=9,isFormation2=10,
 isHomeToBuild=11,isFactoryBuild=12,isHomeToFeed=13,isFeed=14,isHomeToCombine=15,
 isCombine=16,isHomeToQuest=25,isQuest2=27,isHomeToAutoMission=28,isAutoMission=29,
 isHomeToOperation=36,isOperation=37,End=221},
 System={Boolean={},IO={File={WriteAllText=progress,AppendAllText=progress}},
 Array={CreateInstance=function(t,n) assert(t==CS.System.Boolean and n==0) return {Length=n} end}},
 GameData={name='GameData',listGun=container(),listMission=container(),listMissionInfo=container(),
 listAutoMissionAction={Count=0,Add=function(self,x) self[0]=x self.Count=1 end},
 AnalysisMissionResult=function() return 91 end,UpdateTeamList=function() updates=updates+1 end},
 GF={Battle={Gun=function(id,gid,b) assert(b==false) return {id=id,gid=gid} end}},
 Mission=function(r)return {id=tonumber(r.mission_id),winCount=0,counter=0} end,
 AutoMissionAction=function(r)return {info={missionId=r.auto_mission_id},restTime=30,listTeamId={Count=1,[0]=2}} end,
 UnityEngine={Application={persistentDataPath="mock"},
 Object={FindObjectsOfType=function() return {Length=1,[0]={RefreshUIAfterGift=function() refreshed=refreshed+1 end}} end}}}
CS.UnityEngine.SystemInfo={graphicsDeviceType="OpenGLES3"}
CS.Utility={loadedLevelName="Formation"}
for name in ("GashaponController PlayerReturnPVCtrl PlayerRecallCtrl HomeController HomeAdjutantController AdjutantInfo "..
             "CommonController PassBuyPassBoxController PassOrderUserData PassOrderController CommonTopController"):gmatch("%S+") do
 CS[name]={name=name}
end
"""
lua.execute(host)
lua.compile(source, name="3060/ConnectionController")()
expected = {
    "ConnectionController.ReLogin", "ConnectionController.EnqueueAndRequest",
    "RequestHomeData.SuccessJsonHandleData", "RequestGiveGiftToGun.SuccessJsonHandleData",
    "GameData.AnalysisMissionResult", "RequestStartAutoMission.SuccessJsonHandleData",
    "DeploymentController.RequestStartTurnHandle", "MallGood.RequestBuyGoodHandle",
    "GuideManagerController.Skip", "CommonGuideController.RequestSetGuideInfo",
    "CommonGuideController.ChangeGuideStatus", "CommonGuideController.SetGuideFinish",
    "CommonGuideController.InstantiateGuideCanvas", "GuideManagerController.InvokeShowSkipRight",
    "GuideManagerController.InvokeShowSkipLeft", "GashaponController.UpdateCurrentGashaPoolExchangCoin",
    "PlayerReturnPVCtrl.StartPlayPV", "HomeAdjutantController.InitAdjutant", "CommonController.PlayAudio",
}
g = lua.globals()
assert len(expected) == 19 and set(g.hooks) == expected, set(g.hooks) ^ expected
vulkan = LuaRuntime()
vulkan.execute(host)
vulkan.globals().CS.UnityEngine.SystemInfo.graphicsDeviceType = "Vulkan"
vulkan.compile(source, name="3060/Vulkan")()
assert set(vulkan.globals().hooks) == expected
assert not list(vulkan.globals().collisions.values()) and not list(vulkan.globals().errors.values())
bp = (root / "docs/patches/pass_buy_3010.lua").read_bytes()
lua.compile(bp, name="3010/PassBuyPassBoxController")()
expected |= {"PassBuyPassBoxController.Start", "PassOrderUserData.UnlockLevel"}
assert len(expected) == 21 and set(g.hooks) == expected
lua.execute("""
local d=CS.GameData
assert(hooks["ConnectionController.ReLogin"]()==53)
assert(not CS.CommonSceneManagerController.instance.needResetBuildScene)
local r={functionName='Index/getResourceInMail',complateHandler=function() return 77 end,
 GetJson=function()return row({gun_with_user_add_list={Count=1,[0]=row({id=9,gun_id=4})}}) end}
assert(hooks["ConnectionController.EnqueueAndRequest"](r)==r)
assert(r.complateHandler({text='{}'})==77 and d.listGun[9].gid==4)
local old=d.listGun[9]
local native=0
local t={SuccessJsonHandleData=function(self,x) native=native+1 return 7 end}
hooks["RequestHomeData.SuccessJsonHandleData"](t,row({gf_guide_roster={Count=1,[0]=row({id=9,gun_id=5})},index_getmaillist={Count=0}}))
assert(d.listGun.Count==1 and old==d.listGun[9])
assert(hooks["RequestGiveGiftToGun.SuccessJsonHandleData"](t,row({gf_gift_after=row({gun_with_user_id=9,gun_exp=3000,gun_level=6,favor=21,life=73})}))==7)
assert(old.experience==3000 and old.level==6 and old.favor==21 and old.life==73 and refreshed==1)
hooks["RequestGiveGiftToGun.SuccessJsonHandleData"](t,row({status=0}))
assert(refreshed==1 and native==3)
d.listMissionInfo[5]={id=5}
local result=row({gf_story_rows={Count=2,[0]=row({mission_id=5,is_open=1,counter=2}),[1]=row({mission_id=6,is_close=1})}})
assert(hooks["GameData.AnalysisMissionResult"](result)==91)
hooks["GameData.AnalysisMissionResult"](result)
assert(d.listMission.Count==1 and d.listMission[5].counter==2 and not d.listMission[6])
t.isQuick=0 t.autoMissionInfo={missionId=5} t.listTeamIds={Count=1,[0]=2}
local timed=row({auto_mission_act_info={Count=1,[0]=row({auto_mission_id=5})}})
hooks["RequestStartAutoMission.SuccessJsonHandleData"](t,timed)
assert(d.listAutoMissionAction.Count==1 and native==3)
t.isQuick=1 hooks["RequestStartAutoMission.SuccessJsonHandleData"](t,timed) assert(native==4)
print("PASS relogin, mail, home, gift, locked/unlocked, timed and quick")
""")


# 回放时仅把关卡字段交给 VM，不读帐号数据。
def replay(rows,expected):
 d=lua.globals().CS.GameData
 d.listMission=lua.globals().container()
 d.listMissionInfo=lua.globals().container()
 arr=lua.table(Count=len(rows))
 for j,r in enumerate(rows):
  mid=int(r['mission_id'])
  d.listMissionInfo[mid]=lua.table(id=mid)
  arr[j]=lua.globals().row(lua.table_from({k:r[k] for k in ('mission_id','counter','win_counter','is_open','is_close')}))
 wrap=lua.globals().row
 response=wrap(lua.table(mission_win_result=wrap(lua.table(gf_story_rows=arr))))
 for _ in range(2):
  assert lua.globals().hooks["GameData.AnalysisMissionResult"](response,True)==91
  found={k for k in d.listMission.keys() if type(k)==int}
  assert found==expected and d.listMission.Count==len(expected),(found,expected)

# 190313 两次 startTurn 的关卡行，缺少私人证据文件时仍可重放。
for path,ids in [('private/captures/REG03-190313-230637/trace.json',[5,6,11]),
                 ('evidence/device/REG03-second-20261222-231527-991632.json',[6,7])]:
 if (w/path).exists():
  obj=json.loads((w/path).read_bytes())
  rows=obj['response'] if 'response' in obj else obj['mission_win_result']['gf_story_rows']
 else:
  rows=[dict(mission_id=str(mid),is_open='1',is_close='0',counter=str(int(j==0)),win_counter=str(int(j==0))) for j,mid in enumerate(ids)]
 replay(rows,set(ids))
print('PASS both 190313 settlements, duplicate delivery')

lua.execute(r"""
local d=CS.GameData
local apply=hooks["GameData.AnalysisMissionResult"]
local old=d.listMission[6]
old.winCount=9 old.counter=12
d.listMissionInfo[8]={id=8}
d.listMissionInfo[9]={id=9}
local rows={Count=7,[0]=row({mission_id=6,is_open=1,counter=1,win_counter=1}),
 [1]=row({mission_id=9,is_open=0}),[2]=row({mission_id=9,is_open=1,is_close=1}),
 [3]=row({mission_id=9}),[4]=row({mission_id=111111,is_open=1}),
 [5]={},[6]=row({mission_id=8,is_open=1,counter=2})}
local win=row({mission_win_result=row({gf_story_rows=rows})})
local native=d.AnalysisMissionResult
d.AnalysisMissionResult=function(data,flag) assert(data==win and flag==true) return false end
assert(apply(win,true)==false)
d.AnalysisMissionResult=native
apply(win,false)
apply(row({mission_lose_result=row({gf_story_rows=rows}),gf_story_rows=rows}),true)
apply(row({mission_win_result=row({})}),true)
assert(d.listMission.Count==2)
local ctor=CS.Mission
CS.Mission=function(r)
 assert(not r)
 return setmetatable({counter=0,winCount=0},{__newindex=function(t,k,v)
  if k=='missionInfo' then rawset(t,'id',v.id) end
  rawset(t,k,v)
 end})
end
assert(#errors==0)
assert(apply(win,true)==91)
-- 第 6 行故意传入无 Contains 的对象，单行错误须被保护并继续处理第 7 行。
assert(#errors==1 and errors[1]=="callback failed\n")
errors={}
CS.Mission=ctor
assert(d.listMission.Count==3 and d.listMission[8].counter==2 and not d.listMission[9])
assert(old==d.listMission[6] and old.counter==12 and old.winCount==9)
print("PASS native rejection, loss, missing or closed, fallback constructor, malformed sibling, no rollback")
""")

# 同一宿主连续触发新旧挂接。保留原生调用顺序、返回值和原有编队实例。
lua.execute("""
local d=CS.GameData
local paints,turns=0,0
local spots=CS.DeploymentBackgroundController.Instance.listSpot
local enemy={id=106,spotAction={belong=1},UpdateColor=function(self,side,force)
 assert(turns==1 and side==2 and force==false)
 paints=paints+1
end}
spots:Add(enemy)
spots:Add({id=99,spotAction={belong=1},UpdateColor=function() error("friendly spot") end})
local turn={RequestStartTurnHandle=function(self,data)
 turns=turns+1 enemy.spotAction.belong=2 return 17
end}
local ids={Count=3,[0]={Int=106},[1]={Int=99},[2]={Int=404}}
local start=hooks["DeploymentController.RequestStartTurnHandle"]
assert(start(turn,row({gf_enemy_surround=ids}))==17)
assert(start(turn,row({gf_enemy_surround=ids,night_spots={}}))==17)
assert(start(turn,row({}))==17 and turns==3 and paints==1)

local prev,orders=updates,0
local buy=hooks["MallGood.RequestBuyGoodHandle"]
local good={RequestBuyGoodHandle=function(self,data)
 if orders==0 then assert(not d.listGun[42] and updates==prev) end
 orders=orders+1
 return 77,nil,"ok",nil
end}
local batch={Count=2,[0]=row({id="42",gun_id="46"}),[1]=row({id=9,gun_id=10})}
local reply=row({status=1,gf_gun_add_list=batch})
local ret=table.pack(buy(good,reply))
assert(ret.n==4 and ret[1]==77 and ret[2]==nil and ret[3]=="ok" and ret[4]==nil)
assert(d.listGun.Count==2 and d.listGun[42].gid==46 and d.listGun[9].gid==4 and updates==prev+1)
local gun=d.listGun[42]
buy(good,reply)
buy(good,row({status=0,gf_gun_add_list=batch}))
buy(good,row({status=1}))
assert(orders==4 and updates==prev+2 and gun==d.listGun[42] and d.listGun.Count==2)

local bits={Length=221}
for i=0,220 do bits[i]=false end
bits[4]=true
local c={arrGuideStatus=bits,currentGuide=12}
CS.CommonGuideController.Instance=c
local sends,skips,finished=0,0,0
local function send(self)
 assert(self.arrGuideStatus==bits and bits.Length==221)
 sends=sends+1
end
function c:RequestSetGuideInfo()
 return (hooks["CommonGuideController.RequestSetGuideInfo"] or send)(self)
end
local manager={currentGuide=12}
function manager:Skip()
 skips=skips+1
 local a=c.arrGuideStatus
 assert(a.Length==0)
 for i=0,a.Length-1 do a[i]=true end
 c.currentAction=function() finished=finished+1 end
 c:RequestSetGuideInfo()
end
hooks["GuideManagerController.Skip"](manager)
c.currentAction()
assert(sends==1 and skips==1 and finished==1 and c.arrGuideStatus==bits)
for i=0,220 do assert(bits[i]==(i==4 or i==11 or i==12)) end
function c:ChangeGuideStatus(url)
 if url=="Operation/startOperation" then bits[36]=true bits[37]=true end
end
function c:SetGuideFinish(k) bits[k]=true end
for n=1,2 do
 hooks["CommonGuideController.ChangeGuideStatus"](c,"Gun/teamGun")
 assert(not bits[7] and not bits[10])
 hooks["CommonGuideController.ChangeGuideStatus"](c,"Operation/startOperation")
 hooks["CommonGuideController.SetGuideFinish"](c,8)
 assert(sends==3 and bits[36] and bits[37] and bits[8] and not bits[9])
end
""")
lua.execute("""
-- 二队未达标保留原生画布，达到门槛后只同步 7 和 10。
local guns={Count=7,GetDataByIndex=function(self,i) return {id=i+1,teamId=i<5 and 1 or 2} end}
CS.GameData.listGun=guns
CS.UnityEngine.Object.FindObjectOfType=function() end
local a={Length=221}
for i=0,220 do a[i]=false end
local native,sent=0,0
local c={arrGuideStatus=a,CheckGuide=function() return false end,
 InstantiateGuideCanvas=function() native=native+1 end,RequestSetGuideInfo=function() sent=sent+1 end}
local canvas=hooks["CommonGuideController.InstantiateGuideCanvas"]
canvas(c,"TextGuide/Guide-Formation2Type2",9)
assert(native==1 and sent==0)
guns.Count=10
canvas(c,"TextGuide/Guide-Formation2Type2",9)
assert(native==1 and sent==1)
for i=0,220 do assert(a[i]==(i==7 or i==10)) end
for _,side in ipairs({"Right","Left"}) do
 local calls,raised=0,0
 local button={gameObject={activeInHierarchy=true},GetSiblingIndex=function() return 4 end,
  SetAsLastSibling=function() assert(calls==1) raised=raised+1 end}
 local mask={gameObject={activeInHierarchy=true},GetSiblingIndex=function() return 12 end}
 local parent={Find=function(_,name)
  if name=="MaskImage" then return mask end
  assert(name==side.."SkipButton") return button
 end}
 local name="InvokeShowSkip"..side
 local manager={transform={parent=parent},[name]=function() calls=calls+1 end}
 hooks["GuideManagerController."..name](manager)
 mask.gameObject.activeInHierarchy=false
 hooks["GuideManagerController."..name](manager)
 assert(raised==1 and calls==2)
end

local d=CS.GameData
d.listGashaInfo={Count=2,[0]={id=2025},[1]={id=22135}}
local u={[2025]=99,[22135]=0}
d.userInfo=u
function u:GetGashaPoolExchangeCoinByPoolId(id) return self[id] end
function u:SetGashaPoolExchangeCoinByPoolId(id,total) self[id]=total end
local update=hooks["GashaponController.UpdateCurrentGashaPoolExchangCoin"]
local pool={UpdateCurrentGashaPoolExchangCoin=function(self,total) u[2025]=total return 42 end}
for _,value in ipairs({110,0}) do
 assert(update(pool,value)==42 and u[2025]==value and u[22135]==value)
end

local pv=hooks["PlayerReturnPVCtrl.StartPlayPV"]
local dest,muted,volume,restore
local child={name="Vedio",gameObject={SetActive=function(_,v) muted=not v end}}
local recall={transform={Find=function(_,k) assert(k=="Vedio") return child end}}
local ctrl={StartPlayPV=function(self) self.started=true end,
 gameObject={GetComponentInChildren=function(_,k) assert(k==CS.PlayerRecallCtrl) return recall end}}
CS.CommonController.GotoScene=function(name) dest=name end
CS.ConfigData={BGMValue=0.5}
CS.CommonAudioController={SetBGMSoundVolume=function(v) volume=v end}
CS.CommonController.Invoke=function(f,t,r,repeatCall)
 assert(t==0 and r==recall and not repeatCall) restore=f
end
pv(ctrl)
assert(ctrl.started and recall.isPlaying and muted and not volume and not dest)
restore()
assert(volume==0.5 and not dest)
ctrl.StartPlayPV=function() error("load") end
local prior=#errors
pv(ctrl)
assert(dest=="Home" and #errors==prior+1 and errors[#errors]=="[returnback] PV load failed, returning Home")
table.remove(errors)

local info={gunInfo={},isSingle=true,isDamage=false,skinid=0,adjutantSkinId=0,mod=0,
 GetVoiceDialogCode=function() return "demo" end}
local initialized,shown=0,0
local adj={isAdjutantLive2D=false,adjutantInfo=info,InitAdjutant=function() initialized=initialized+1 end}
CS.CommonAudioController={Instance={GetCharacterDialog=function(_,code,key)
 assert(code=="demo" and key=="HELLO") return "hello" end}}
CS.HomeController.Instance={adjutantController=adj,goDialogue={activeSelf=false},
 UpdateDialogText=function(_,text,visible) assert(text=="hello" and visible) shown=shown+1 end}
CS.HomeController.isLogin=true
local greet=hooks["HomeAdjutantController.InitAdjutant"]
greet(adj)
adj.isAdjutantLive2D=true
greet(adj)
assert(initialized==2 and shown==1)
local play=hooks["CommonController.PlayAudio"]
CS.CommonController.PlayAudio=function(button) return button end
CS.Utility.loadedLevelName="Battle"
assert(play("Tutorial")==nil and play("Home")=="Home")
CS.Utility.loadedLevelName="Home"
assert(play("Tutorial")=="Tutorial")
""")

lua.execute("""
-- 伪造跨期确认必须被忽略，匹配当期才同步余额和付费层级。
local order={id=45}
local pass={extraBonus=0}
local user={dynamicDataMap={ContainsKey=function(_,i) return i==45 end,
 get_Item=function() return pass end},HasActivePassOrder=function() return order end,
 UnlockLevel=function() return 0 end}
CS.PassOrderUserData.Instance=user
CS.PassOrderUserData.PassOrderUnLockType={PassOrderUnLockTypeAdvanced=2}
local unlock=hooks["PassOrderUserData.UnlockLevel"]
local function button()
 return {onClick={RemoveAllListeners=function() end},AddOnClick=function(self,fn) self.click=fn end}
end
local box={normalPassBuy_Btn=button(),deluxePassBtn_Buy_Btn=button(),currentOrder=order,
 normalPassBuyPrice_Tex={},gameObject={activeInHierarchy=true},Start=function(self) self.started=true end,
 RefreshPriceLabel=function() end}
local page={buyPassController=box,currentOrder=order,Hidden=function(self) self.closed=true end,
 RefreshListUI=function(self) self.level=unlock(user,45) end,
 RefreshGetAllBtnStatus=function(self,force) self.refreshed=force end}
CS.UnityEngine.Object.FindObjectOfType=function(cls) assert(cls==CS.PassOrderController) return page end
local d=CS.GameData
d.userInfo={gem=100}
local top,fx,reply=0,0,nil
CS.CommonTopController.TriggerRefershResourceEvent=function() top=d.userInfo.gem end
CS.PassGetItemData=function() return {} end
CS.Performance=function(data) assert(data.normalPay) return data end
d.queuePerformance={Enqueue=function(_,obj) assert(obj.normalPay) end}
CS.UIManager={Instance={DequeuePerformance=function() fx=fx+1 end}}
CS.RequestGetBonus=function(id,t,p) assert(id==45 and t==99 and p==1) return {} end
xlua.get_generic_method=function(cls,key)
 assert(cls==CS.ConnectionController and key=="CreateConnection")
 return function(t) assert(t==CS.RequestGetBonus) return function(req,cb) reply=cb end end
end
CS.ConnectionController.DecodeAndMapJson=function(text) return text end
hooks["PassBuyPassBoxController.Start"](box)
assert(box.started and box.normalPassBuyPrice_Tex.text=="钻石 30" and unlock(user,45)==0)
box.normalPassBuy_Btn.click()
reply({text=row({gf_bp=row({battlepass_id=44,gem=70,purchased=1})})})
assert(d.userInfo.gem==100 and unlock(user,45)==0 and fx==0)
box.deluxePassBtn_Buy_Btn.click()
local ack={text=row({gf_bp=row({battlepass_id=45,gem=70,purchased=1})})}
reply(ack)
reply(ack)
assert(pass.extraBonus==1 and unlock(user,45)==2 and unlock(user,44)==0)
assert(d.userInfo.gem==70 and top==70 and page.closed and page.level==2 and page.refreshed and fx==1)
""")
assert set(g.called) == set(g.hooks) == expected
assert not list(g.collisions.values()) and not list(g.errors.values()), list(g.errors.values())
print("PASS Lua 5.3, 19 + 2 named callbacks invoked, 0 collisions, 0 unexpected errors")
for method in sorted(expected):
    print(method, g.called[method])

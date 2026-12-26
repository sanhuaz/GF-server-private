local util = require 'xlua.util'
xlua.private_accessible(CS.ConnectionController)
xlua.private_accessible(CS.Request)
local EnqueueAndRequest = function(request)
    if CS.ConnectionController.currentRequest ~= nil then
        if CS.ConnectionController.currentRequest.sceneName ~= CS.Utility.loadedLevelName then
            if CS.ConnectionController.currentRequest.timeOut then
                CS.ConnectionController.existsRequest = false;
            end
        end
    end
    return CS.ConnectionController.EnqueueAndRequest(request)
end

local ReLogin = function()
    CS.CommonSceneManagerController.instance.needResetBuildScene = false;
    return CS.ConnectionController.ReLogin()
end

util.hotfix_ex(CS.ConnectionController,'ReLogin',ReLogin)
-- Home, mail rewards and squad formation must all see the same inventory.
local function installGuide()
 local C,G,D=CS.CommonGuideController,CS.GuideType,CS.GameData
 local function note(s) print("[guide] "..s) end
 local function protect(f,...)
  local ok=pcall(f,...)
  if not ok then note("sync error") end
 end
 -- 仅补客户端缺失的新号奖励实例，不覆盖已编队人形。
 local function updateGuns(rows)
  if not rows then return end
  local guns=D.listGun
  for i=0,rows.Count-1 do
   local row=rows[i]
   local id=tonumber(row:GetValue("id").String)
   if id and id>0 and guns:GetDataById(id)==nil then
    local gid=tonumber(row:GetValue('gun_id').String)
    local gun=CS.GF.Battle.Gun(id,gid,false)
    if gun and tonumber(gun.id)==id and not guns:ContainsKey(id) then
     guns:Add(gun)
    end
   end
  end
 end
 -- 原生商店先发本地奖励、扣款，返回后只补服务端新建的人形。
 local function syncMall(data)
  if not data or not data:Contains("gf_gun_add_list") then return end
  if data:GetValue("status").Int~=1 then return end
  updateGuns(data:GetValue("gf_gun_add_list"))
  D.UpdateTeamList()
 end
 local function afterMall(data,...)
  protect(syncMall,data)
  return ...
 end
 protect(function()
  local M=CS.MallGood
  xlua.private_accessible(M)
  -- 同时检查类表和 xLua 通过元表暴露的委托。
  if not (rawget(CS.MallGood, "__Hotfix0_RequestBuyGoodHandle") == nil
          and M.__Hotfix0_RequestBuyGoodHandle == nil) then
   note("mall hook occupied")
   return
  end
  util.hotfix_ex(M,"RequestBuyGoodHandle",function(self,data)
   return afterMall(data,self:RequestBuyGoodHandle(data))
  end)
 end)
 local function onResult(name,fn)
  protect(function()
   local T=CS[name]
   xlua.private_accessible(T)
   util.hotfix_ex(T,"SuccessJsonHandleData",function(self,data)
    self:SuccessJsonHandleData(data)
    protect(fn,data)
   end)
  end)
 end

 local function receive(req,www)
  local data=req:GetJson(www.text)
  if data and data:Contains('gun_with_user_add_list') then
   updateGuns(data:GetValue('gun_with_user_add_list'))
   D.UpdateTeamList()
  end
 end
 -- 单封领奖走通用 Request 的 WWW 完成回调。保留原有回调及其返回值。
 local function wrapMail(req)
  if req and req.functionName=='Index/getResourceInMail' and req.complateHandler then
   local cb=req.complateHandler
   req.complateHandler=function(www)
    protect(receive,req,www)
    return cb(www)
   end
  end
 end
 local enqueue=EnqueueAndRequest
 EnqueueAndRequest=function(req)
  protect(wrapMail,req)
  return enqueue(req)
 end
 local function active()
  return CS.UnityEngine.Object.FindObjectOfType(typeof(CS.GuideManagerController))~=nil
 end
 local function openHomeQuest()
  if CS.Utility.loadedLevelName~="Home" then return end
  local c=C.Instance
  if c:CheckGuide(G.isDeploymentFinishRound) and not c:CheckGuide(G.isHomeToQuest) and not active() then
   c:InstantiateGuideCanvas("TextGuide/Guide-HomeQuest",G.isHomeToQuest,false)
  end
 end
 local function home(data)
  if not data:Contains("gf_guide_roster") then return end
  protect(updateGuns,data:GetValue("gf_guide_roster"))
  local rows=data:GetValue("index_getmaillist")
  for i=0,rows.Count-1 do
   local row=rows[i]
   if row:GetValue("title").String=="main_quest-10000001" and tonumber(row:GetValue("if_received").String)==0 then
    local mail=D.listMail:GetDataById(tonumber(row:GetValue("id").String))
    if mail and mail.type==CS.MailType.other and row:GetValue("remark").String=="local_main_1" then
     mail.subId=1
     mail.type=CS.MailType.__CastFrom(10)
    end
    CS.CommonController.Invoke(function() protect(openHomeQuest) end,2,CS.CommonAudioController.Instance)
    return
   end
  end
 end
 onResult("RequestHomeData",home)

 local R=CS.RequestStartAutoMission
 xlua.private_accessible(R)
 -- 普通自律开始时按登录数据结构加载计时任务，避免把出击响应当作结算。
 local function startTimed(req,data)
  if tonumber(req.isQuick)~=0 or not data:Contains('auto_mission_act_info') then return false end
  local mid=tonumber(req.autoMissionInfo.missionId)
  local mission=D.listMission:GetDataById(mid)
  if not mission then return false end
  local rows=data:GetValue('auto_mission_act_info')
  for i=0,rows.Count-1 do
   local row=rows[i]
   if tonumber(row:GetValue('auto_mission_id').String)==mid then
    local action=CS.AutoMissionAction(row)
    if action.restTime<=0 or action.listTeamId.Count~=req.listTeamIds.Count then return false end
    for j=0,action.listTeamId.Count-1 do
     if action.listTeamId[j]~=req.listTeamIds[j] then return false end
    end
    req.mission=mission
    local list=D.listAutoMissionAction
    for j=0,list.Count-1 do
     if list[j].info.missionId==mid then
      list[j]=action
      return true
     end
    end
    list:Add(action)
    return true
   end
  end
  return false
 end
 util.hotfix_ex(R,'SuccessJsonHandleData',function(self,data)
  local ok,started=pcall(startTimed,self,data)
  if ok and started then return end
  if not ok then note('timed error') end
  self:SuccessJsonHandleData(data)
 end)
end
if not pcall(installGuide) then print("[guide] install failed") end
util.hotfix_ex(CS.ConnectionController,'EnqueueAndRequest',EnqueueAndRequest)

-- 原生回调先处理作者顶层经验字段。补丁按服务端绝对值同步，不能再次加经验。
do
 local function syncGift(data)
  if not data or not data:Contains("gf_gift_after") then return end
  local row=data:GetValue("gf_gift_after")
  local gun=CS.GameData.listGun:GetDataById(row:GetValue("gun_with_user_id").Int)
  if not gun then return end
  local function set(field,key)
   local value=row:GetValue(key).Int
   if gun[field]~=value then gun[field]=value end
  end
  set("experience","gun_exp")
  set("level","gun_level")
  set("favor","favor")
  set("life","life")
  local controllers=CS.UnityEngine.Object.FindObjectsOfType(typeof(CS.GunStateController))
  if controllers then
   for j=0,controllers.Length-1 do controllers[j]:RefreshUIAfterGift() end
  end
 end
 local ok=pcall(function()
  util.hotfix_ex(CS.RequestGiveGiftToGun,"SuccessJsonHandleData",function(self,data)
   local result=self:SuccessJsonHandleData(data)
   if not pcall(syncGift,data) then print("[gf-gift] sync failed") end
   return result
  end)
 end)
 if not ok then print("[gf-gift] install failed") end
end

-- 只消费后端返回的已解锁关卡。不根据关卡号猜下一关，不替换原生签到回调。
do
-- 独立于 Unity 日志回调。仅记录本次补丁的固定事件与关卡编号。
local remaining=64
local function note(msg)
 if remaining<=0 then return end
 remaining=remaining-1
 local ok=pcall(function()
  local path=CS.UnityEngine.Application.persistentDataPath.."/gf_progress_190314.log"
  local file=CS.System.IO.File
  if remaining==63 then file.WriteAllText(path,msg.."\n")
  else file.AppendAllText(path,msg.."\n") end
 end)
 if not ok then pcall(print,"[gf-progress] "..msg) end
end
local function guarded(f,...)
 if not pcall(f,...) then note("callback failed") end
end
local function syncRow(row)
 local function num(key)
  if row:Contains(key) then return tonumber(row:GetValue(key).String) end
 end
 local id=num('mission_id')
 if not id or id<=0 or id%1~=0 or num('is_close')==1 or num('is_open')~=1 then return end
 local list=CS.GameData.listMission
 local m=list:GetDataById(id)
 if not m then
  local info=CS.GameData.listMissionInfo:GetDataById(id)
  if not info then note("missing info "..id) return end
  local ok,v=pcall(function()
   local parsed=CS.Mission(row)
   if parsed and tonumber(parsed.id)==id then return parsed end
  end)
  if not ok or not v then
   v=CS.Mission()
   v.missionInfo=info
  end
  if not list:ContainsKey(id) then list:Add(v) end
  m=list:GetDataById(id)
  note("unlock "..id.." "..tostring(m~=nil))
 end
 if m then
  local wins,count=num('win_counter'),num('counter')
  if wins then guarded(function() m.winCount=math.max(m.winCount,wins) end) end
  if count then guarded(function() m.counter=math.max(m.counter,count) end) end
 end
end
local function sync(data)
 -- 回合、移动、撤退及补投共用根响应。兼容直接传入胜利对象的调用。
 if data:Contains('mission_lose_result') then return end
 if data:Contains('mission_win_result') then data=data:GetValue('mission_win_result') end
 if not data:Contains('gf_story_rows') then return end
 local rows=data:GetValue('gf_story_rows')
 note("rows "..rows.Count)
 for i=0,rows.Count-1 do guarded(syncRow,rows[i]) end
end
guarded(function()
 xlua.private_accessible(CS.GameData)
 util.hotfix_ex(CS.GameData,'AnalysisMissionResult',function(data,...)
  local result=CS.GameData.AnalysisMissionResult(data,...)
  -- 原生可能先探测失败再探测胜利，只同步被接受的胜利。
  local winFlag=...
  if result~=false and winFlag~=false then guarded(sync,data) end
  return result
 end)
 note("mission installed")
end)
end

-- 白天我方回合开始时，原生 CheckSpotState 早于 AnalysisDaySpot。
-- 仅补画已经归敌的合围点，使用增援时的 UpdateColor 参数，不改模型或演出队列。
do
 local function repaint(id)
  local spot=CS.DeploymentBackgroundController.Instance.listSpot:GetDataById(id)
  if spot and spot.spotAction and spot.spotAction.belong==CS.Belong.enemy then
   spot:UpdateColor(spot.spotAction.belong,false)
  end
 end
 local function afterTurn(data)
  if not data:Contains('gf_enemy_surround') or data:Contains('night_spots') then return end
  local ids=data:GetValue('gf_enemy_surround')
  for i=0,ids.Count-1 do
   if not pcall(repaint,ids[i].Int) then print('[gf-surround] repaint failed') end
  end
 end
 local ok=pcall(function()
  xlua.private_accessible(CS.DeploymentController)
  xlua.private_accessible(CS.DeploymentSpotController)
  util.hotfix_ex(CS.DeploymentController,'RequestStartTurnHandle',function(self,data)
   local result=self:RequestStartTurnHandle(data)
   if not pcall(afterTurn,data) then print('[gf-surround] callback failed') end
   return result
  end)
 end)
 if not ok then print('[gf-surround] install failed') end
end

-- BUG-18, Android 3.0600_506. Keep the native confirmation and cleanup.
do
 local function install()
  local C,M,G=CS.CommonGuideController,CS.GuideManagerController,CS.GuideType
  xlua.private_accessible(C)
  xlua.private_accessible(M)
  -- These four methods return void. Reinstall even if the original raises.
  local function hook(t,name,fn)
   local function invoke(...)
    xlua.hotfix(t,name,nil)
    local ok,err=pcall(fn,...)
    xlua.hotfix(t,name,invoke)
    if not ok then error(err,0) end
   end
   xlua.hotfix(t,name,invoke)
  end
  local function id(v)
   assert(v~=nil)
   return tonumber(v) or CS.System.Convert.ToInt32(v)
  end
  local groups,ready,scope={},false,nil
  local function skip(manager)
   if not ready or scope then return end
   local c=C.Instance
   local a=c.arrGuideStatus
   local k=id(manager.currentGuide)
   if k~=id(c.currentGuide) or k<0 or k>=a.Length or k>=id(G.End) then return end
   local targets=groups[k] or {k}
   local delta={}
   for _,i in ipairs(targets) do
    if i<0 or i>=a.Length then return end
    if not a[i] then delta[i]=true end
   end
   local spare=false
   for i=0,a.Length-1 do
    if not a[i] and not delta[i] then spare=true break end
   end
   if not spare then return end
   -- Native Skip iterates the current array, sets currentAction and requests once.
   -- Give just that synchronous call an empty buffer and defer its request.
   local empty=CS.System.Array.CreateInstance(typeof(CS.System.Boolean),0)
   local frame={owner=c}
   local previous=c.currentAction
   scope=frame
   local ok=pcall(function()
    c.arrGuideStatus=empty
    assert(c.arrGuideStatus.Length==0)
    manager:Skip()
   end)
   scope=nil
   c.arrGuideStatus=a
   if not ok or not frame.requested then
    c.currentAction=previous
    print("[guide] skip interrupted")
    return
   end
   for i in pairs(delta) do a[i]=true end
   if not pcall(function() c:RequestSetGuideInfo() end) then
    for i in pairs(delta) do a[i]=false end
    c.currentAction=previous
    print("[guide] skip send failed")
   end
  end
  hook(M,"Skip",function(self)
   if not pcall(skip,self) then print("[guide] skip failed") end
  end)
  hook(C,"RequestSetGuideInfo",function(self)
   if scope then
    if self==scope.owner then scope.requested=true end
    return
   end
   return self:RequestSetGuideInfo()
  end)
  -- Mirror the seven 190314 groups by enum name. GoHome is shared by several flows.
  local function group(...)
   local list={}
   for i=1,select("#",...) do list[i]=id(select(i,...)) end
   for _,k in ipairs(list) do groups[k]=list end
  end
  group(G.isHomeToFormation,G.isFormation,G.isFormationBuildTeam,G.isGoHome)
  groups[id(G.isGoHome)]=nil
  group(G.isHomeToFormation2,G.isFormation2Type1,G.isFormation2Type2,G.isFormation2)
  group(G.isHomeToBuild,G.isFactoryBuild)
  group(G.isHomeToFeed,G.isFeed)
  group(G.isHomeToCombine,G.isCombine)
  group(G.isHomeToQuest,G.isQuest2)
  group(G.isHomeToAutoMission,G.isAutoMission)
  group(G.isHomeToOperation,G.isOperation)
  local routes={
   ["Gun/developGun"]=groups[id(G.isFactoryBuild)],
   ["Gun/teamGun"]=groups[id(G.isFormation2)],
   ["Operation/startOperation"]=groups[id(G.isOperation)]
  }
  -- Only sync an actual native transition. Never infer completion from a URL.
  local function advance(c,keys,fn,arg)
   if scope or not keys or not c.arrGuideStatus then return fn(c,arg) end
   local before={}
   for _,k in ipairs(keys) do
    if k<c.arrGuideStatus.Length then before[k]=c.arrGuideStatus[k] end
   end
   local result=fn(c,arg)
   local a=c.arrGuideStatus
   if a then
    for k,was in pairs(before) do
     if not was and k<a.Length and a[k] then
      if not pcall(function() c:RequestSetGuideInfo() end) then
       print("[guide] progress send failed")
      end
      break
     end
    end
   end
   return result
  end
  hook(C,"ChangeGuideStatus",function(self,url)
   return advance(self,routes[url],self.ChangeGuideStatus,url)
  end)
  local first,second=id(G.isFormation2Type1),id(G.isFormation2Type2)
  hook(C,"SetGuideFinish",function(self,guide)
   local k=id(guide)
   return advance(self,(k==first or k==second) and {k},self.SetGuideFinish,guide)
  end)
  ready=true
  print("[guide] scoped hooks installed")
 end
 if not pcall(install) then print("[guide] scoped install failed") end
end

-- BUG-18 / 3.0600_506. Close only an already satisfied second-squad guide.
do
 local C,M,G=CS.CommonGuideController,CS.GuideManagerController,CS.GuideType
 local function id(v)
  if type(v)=="userdata" then return CS.System.Convert.ToInt32(v) end
  return v
 end

 local function fullTeams()
  local guns=CS.GameData.listGun
  if not guns or guns.Count<8 then return false end
  local first,second,seen=0,0,{}
  for i=0,guns.Count-1 do
   local gun=guns:GetDataByIndex(i)
   if not gun then return false end
   local key,team=tonumber(gun.id),gun.teamId
   if not key or key<=0 or seen[key] or type(team)~="number" then return false end
   seen[key]=true
   if team==1 then first=first+1 elseif team==2 then second=second+1 end
  end
  return first>=5 and second>=3
 end

 local function finish(self,path,guide)
  local scene,k=CS.Utility.loadedLevelName,id(guide)
  if scene=="Formation" then
   if not ((path=="TextGuide/Guide-Formation2Type1" and k==8)
        or (path=="TextGuide/Guide-Formation2Type2" and k==9)) then return end
  elseif scene~="Home" or path~="TextGuide/Guide-HomeFormation2" or k~=7 then
   return
  end
  local a=self.arrGuideStatus
  if not a or a.Length~=221 or a[10]~=false or type(a[7])~="boolean"
     or self:CheckGuide(G.isFormation2)~=false or not fullTeams() then return end
  -- The server rejects an all-complete course, even a two-bit delta.
  local spare=false
  for i=0,a.Length-1 do
   if i~=7 and i~=10 and a[i]==false then spare=true break end
  end
  if not spare then return end
  -- Native 8 -> 9 normally destroys the root first. Never re-enter its finish logic.
  local O=CS.UnityEngine.Object
  local old=O.FindObjectOfType(typeof(M))
  if old and id(old.currentGuide)==8 then
   local root=old.transform.parent
   if not root or root:Find("GuideManagerController")~=old.transform
      or not root:Find("MaskImage") then return end
   O.DestroyImmediate(root.gameObject)
  end
  local hadHome=a[7]
  a[10]=true
  if not hadHome then a[7]=true end
  if not pcall(function() self:RequestSetGuideInfo() end) then
   a[10]=false
   if not hadHome then a[7]=false end
   print("[guide] squad2 send failed")
  end
  return true
 end

 local function raise(self,button)
  local root=self.transform.parent
  if not root then return end
  local mask=root:Find("MaskImage")
  if not mask or not mask.gameObject.activeInHierarchy then return end
  local t=root:Find(button)
  if t and t.gameObject.activeInHierarchy and t:GetSiblingIndex()<mask:GetSiblingIndex() then
   t:SetAsLastSibling()
  end
 end

 -- All three targets return void. Preserve native exceptions after restoring the hook.
 local function hook(t,name,button)
  xlua.private_accessible(t)
  local slot="__Hotfix0_"..name
  if rawget(t,slot)~=nil or t[slot]~=nil then
   print("[guide] occupied "..name)
   return
  end
  local function native(self,...) return self[name](self,...) end
  local function invoke(self,...)
   if not button then
    local ok,done=pcall(finish,self,...)
    if ok and done then return end
    if not ok then print("[guide] squad2 check failed") end
   end
   xlua.hotfix(t,name,nil)
   local ok,err=pcall(native,self,...)
   xlua.hotfix(t,name,invoke)
   if not ok then error(err,0) end
   if button and not pcall(raise,self,button) then print("[guide] skip order failed") end
  end
  xlua.hotfix(t,name,invoke)
 end
 local function install(t,name,button)
  if not pcall(hook,t,name,button) then print("[guide] install failed "..name) end
 end
 install(C,"InstantiateGuideCanvas")
 install(M,"InvokeShowSkipRight","RightSkipButton")
 install(M,"InvokeShowSkipLeft","LeftSkipButton")
end

-- 仅用于各池共用道具 42 的本地服。原生只覆盖当前池，切页会读目标池缓存。
do
 local function install()
  local util=require 'xlua.util'
  local T,D=CS.GashaponController,CS.GameData
  local name="UpdateCurrentGashaPoolExchangCoin"
  local slot="__Hotfix0_"..name
  xlua.private_accessible(T)
  if rawget(T,slot)~=nil or T[slot]~=nil then return end
  local function mirror(total)
   local pools,u=D.listGashaInfo,D.userInfo
   if pools==nil or u==nil then return end
   for i=0,pools.Count-1 do
    local id=tonumber(pools[i].id)
    if id and id>0 and u:GetGashaPoolExchangeCoinByPoolId(id)~=total then
     u:SetGashaPoolExchangeCoinByPoolId(id,total)
    end
   end
  end
  local function after(total,...)
   if not pcall(mirror,total) then print("[procurement] pool sync failed") end
   return ...
  end
  util.hotfix_ex(T,name,function(self,total)
   return after(total,self:UpdateCurrentGashaPoolExchangCoin(total))
  end)
 end
 if not pcall(install) then print("[procurement] hook unavailable") end
end

-- BUG-25 / 506. Keep the native scene, Director, subtitles, Spine and exit button.
do
 local function home()
  print("[returnback] PV load failed, returning Home")
  if not pcall(function() CS.CommonController.GotoScene("Home") end) then
   print("[returnback] Home unavailable")
  end
 end
 local function live(r)
  -- The 506 prefab binds movieController to this direct child. Even a broken
  -- CriMana reference must not make us disable the root or a sibling.
  local child=r.transform:Find("Vedio")
  if child and child~=r.transform and child.name=="Vedio" then
   child.gameObject:SetActive(false)
  end
  print("[returnback] live PV without video")
 end
 local function sound()
  -- Start mutes the BGM and stops the separate effects source. Match OnComplete.
  CS.CommonAudioController.SetBGMSoundVolume(CS.ConfigData.BGMValue)
 end
 local function available(r)
  if not r.movieController or not r.videoName or r.videoName=="" then return false end
  local path=CS.CommonVideoPlayer.GetFilePathVideo(r.videoName)
  return path and path~="" and CS.System.IO.File.Exists(path)
 end
 local function video(r)
  local player=r.movieController.player
  if not player or tostring(player.status)=="Error" or not available(r) then return false end
  r:PlayerTopVideo(true)
  return tostring(player.status)~="Error"
 end
 local function start(self)
  self:StartPlayPV()
  local r=assert(self.gameObject:GetComponentInChildren(typeof(CS.PlayerRecallCtrl)))
  -- Only gate Update's video branch. Its Director.time check still runs every frame.
  r.isPlaying=true
  local ok,ready=pcall(available,r)
  local play=ok and ready
  if not play then live(r) end
  -- Run after native Start, on this instance only. Keep the original video delay.
  CS.CommonController.Invoke(function()
   if play then
    local called,playing=pcall(video,r)
    if called and playing then return end
    if not pcall(live,r) then return home() end
   end
   if not pcall(sound) then print("[returnback] BGM restore failed") end
  end,play and r.startTime or 0,r,false)
 end
 local function install()
  local ctrl=CS.PlayerReturnPVCtrl
  xlua.private_accessible(ctrl)
  xlua.private_accessible(CS.PlayerRecallCtrl)
  util.hotfix_ex(ctrl,"StartPlayPV",function(self)
   if not pcall(start,self) then home() end
  end)
 end
 if not pcall(install) then print("[returnback] PV hook unavailable") end
end

-- REG-08: complete the non-Live2D login greeting without replaying voice.
do
 local function install()
  local util=require 'xlua.util'
  local H,C=CS.HomeController,CS.HomeAdjutantController
  xlua.private_accessible(H)
  xlua.private_accessible(C)
  xlua.private_accessible(CS.AdjutantInfo)
  local function greet(self)
   if H.isLogin~=true or self.isAdjutantLive2D~=false or self.adjutantInfo2~=nil then return end
   local a=self.adjutantInfo
   if not a or not a.gunInfo or a.isSingle~=true or a.isDamage~=false
      or a.skinid~=0 or a.adjutantSkinId~=0 or a.mod~=0 then return end
   local home=H.Instance
   if not home or home.adjutantController~=self then return end
   local box=home.goDialogue
   if not box or box.activeSelf~=false then return end
   local code=a:GetVoiceDialogCode()
   if type(code)~="string" or code=="" then return end
   local audio=CS.CommonAudioController.Instance
   if not audio then return end
   local line=audio:GetCharacterDialog(code,"HELLO")
   if type(line)=="string" and line:find("%S") then
    home:UpdateDialogText(line,true)
   end
  end
  util.hotfix_ex(C,"InitAdjutant",function(self)
   self:InitAdjutant()
   if not pcall(greet,self) then print("[REG-08] greeting unavailable") end
  end)
 end
 if not pcall(install) then print("[REG-08] install failed") end
end

-- BUG-14: keep the existing track on the tutorial return from Battle.
do
 local function install()
  local util=require 'xlua.util'
  local C=CS.CommonController
  xlua.private_accessible(C)
  util.hotfix_ex(C,"PlayAudio",function(button)
   if button=="Tutorial" then
    local ok,src=pcall(function() return CS.Utility.loadedLevelName end)
    if ok and src=="Battle" then
     print("[BUG-14] Battle -> Tutorial: keep BGM")
     return
    end
   end
   return C.PlayAudio(button)
  end)
 end
 if not pcall(install) then print("[BUG-14] install failed") end
end

local util=require 'xlua.util'
local available=__AVAILABLE__
local count=0
local function log(s)
 if count>=60 then return end
 count=count+1
 pcall(function()
  local U=CS.UnityEngine
  local p=U.Application.persistentDataPath.."/gf_damage24.log"
  U.Debug.Log("[Damage24] "..s)
  if count==1 then CS.System.IO.File.WriteAllText(p,s.."\n")
  else CS.System.IO.File.AppendAllText(p,s.."\n") end
 end)
end
local function attempt(label,fn)
 local ok,e=pcall(fn)
 if not ok then log(label.." "..tostring(e)) end
end
local C=CS.ConfigData
local function enable(where)
 local status={}
 for _,k in ipairs({"showHurt","showHurtNORMAL","showSkinHurt","showSkinHurtNORMAL"}) do
  attempt(k,function()
   local old=C[k]
   if old==false then C[k]=true elseif old==0 then C[k]=1 end
   status[#status+1]=k.."="..tostring(old).."/"..tostring(C[k])
  end)
 end
 log(where.." "..table.concat(status," "))
end
attempt("config",function() xlua.private_accessible(C) end)
enable("load")
attempt("config hook",function()
 util.hotfix_ex(C,"CheckHexieOpen",function(...)
  local result=C.CheckHexieOpen(...)
  enable("config")
  return result
 end)
end)
attempt("gun",function()
 xlua.private_accessible(CS.GunInfo)
 util.hotfix_ex(CS.GunInfo,"CheckSkinIdCanShowDamage",function(self,sid)
  local id
  pcall(function() id=tonumber(self.id) end)
  local skin=tonumber(sid)
  if id and skin and available[id] and available[id][skin] then
   log("resource "..id.."/"..skin)
   return true
  end
  return self:CheckSkinIdCanShowDamage(sid)
 end)
end)
attempt("warehouse",function()
 local T=CS.GunStateController
 xlua.private_accessible(T)
 util.hotfix_ex(T,"InitUIElements",function(self,...)
  enable("warehouse")
  return self:InitUIElements(...)
 end)

 -- 506: the static hit area is a root sibling of Left. Never reuse Recover.
 local function store(self)
  local level=self.currentLoadLevel
  return level==5 or (level~=nil and level==CS.LoadLevel.StoreRoom)
 end
 local function hide(self)
  local left=pcall(function() self.goLeftSwichPicLive2DBtn:SetActive(false) end)
  local area=pcall(function() self.goButtonSwichPic:SetActive(false) end)
  return left and area
 end
 local function valid(obj)
  return obj~=nil and not obj:Equals(nil)
 end
 local function pair(a)
  return a~=nil and a.Length==2 and valid(a[0]) and valid(a[1])
 end
 local function displayed(pic)
  if pic.isLive2D==false then return pic.hurt end
  if pic.isLive2D==true then
   local mode=pic:GetCurrLive2DType()
   if mode==0 or mode==1 then return mode==1 end
  end
 end
 local function preview(self)
  if self.existGun~=true or self.gun==nil or self.goLeft.activeSelf~=true
   or self.goLeftRecoverBtn.gameObject.activeSelf~=false or self.isSkinPreview then return end
  local skin=self.currentSelectSkinId
  if skin~=-1 and (skin<0 or self:IsExistCurrentSelectSkin()~=true) then return end
  local pic=self.picController
  if not valid(pic) then return end
  -- LoadBigPic already applied gun.isDamaged and the native display restrictions.
  local hurt=displayed(pic)
  if type(hurt)~="boolean" then return end
  self.DmgPic=hurt
  if pic.ConfigHexie~=false then return end
  if pic.isLive2D then
   local data=pic.mLive2DData
   if data and data.showDLive2d==true and pic.isHurt==hurt and valid(pic:GetCurrLive2D()) then
    return pic,self.goLeftSwichPicLive2DBtn
   end
  elseif pair(pic.arrPic) and pic.arrPic[0]~=pic.arrPic[1] and pair(pic.arrAlphaPic) then
   -- LoadPic selects the shadow by health. SwitchDamaged may decline that side.
   local alpha=pic.arrAlphaPic[hurt and 1 or 0]
   if self.echelonShadowTexture~=alpha then
    self.echelonShadowTexture=alpha
    self:ChangeGunCampsShadow()
   end
   return pic,self.goButtonSwichPic
  end
 end
 local function refresh(self)
  if not hide(self) then return end
  local pic,button=preview(self)
  if pic then button:SetActive(true) end
 end
 local function switch(self,live,clip)
  local pic,button=preview(self)
  if not pic or not button.activeSelf then hide(self) return end
  if pic.isLive2D~=live or button.activeInHierarchy~=true then return end
  local before=self.DmgPic
  if live then
   -- Same virtual call as SwichPicLive2D, with no path to GunRecover.
   pic:SwitchDamaged(not before,nil,false)
  else
   self:SwichPic(clip)
  end
  if self.picController==pic and (not preview(self) or self.DmgPic==before) then hide(self) end
 end

 local targets={"SwichPic","SwichPicLive2D","OnClickPic","OnClickReturn","LoadPic"}
 for _,name in ipairs(targets) do
  local slot="__Hotfix0_"..name
  if rawget(T,slot)~=nil or T[slot]~=nil then return end
 end
 -- Install both click guards before enabling any entry. Leave other scenes native.
 for _,name in ipairs(targets) do
  local click=name=="SwichPic" or name=="SwichPicLive2D"
  local function native(self,...) return self[name](self,...) end
  util.hotfix_ex(T,name,function(self,...)
   local ok,warehouse=pcall(store,self)
   if not ok and click then return end
   if not ok or not warehouse then return native(self,...) end
   if click then
    ok=pcall(switch,self,name=="SwichPicLive2D",...)
   else
    ok=pcall(native,self,...)
    if ok then ok=pcall(refresh,self) end
   end
   if not ok then
    hide(self)
    log("preview failed "..name)
   end
  end)
 end
end)

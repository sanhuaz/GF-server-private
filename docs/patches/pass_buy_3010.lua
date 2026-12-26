-- 3.0600_506 本地购买。仅替换 3010 同名脚本，保留原有两个钩子。
local util = require 'xlua.util'
xlua.private_accessible(CS.PassBuyPassBoxController)
xlua.private_accessible(CS.PassOrderUserData)
xlua.private_accessible(CS.PassOrderController)
xlua.private_accessible(CS.GameData)
xlua.private_accessible(CS.CommonTopController)

local PRICE = 30

local function protect(label, fn)
    local ok, value = pcall(fn)
    if not ok then
        print('[bp] ' .. label .. ' failed')
        return nil
    end
    return value
end

local function rowFor(user, id)
    local map = user.dynamicDataMap
    if map and map:ContainsKey(id) then return map:get_Item(id) end
end

local function unlocked(row)
    return row and not row.isExpired and tonumber(row.extraBonus) == 1
end

local function myUnlockLevel(self, bpId)
    if protect('row', function() return unlocked(rowFor(self, bpId)) end) then
        return CS.PassOrderUserData.PassOrderUnLockType.PassOrderUnLockTypeAdvanced
    end
    return self:UnlockLevel(bpId)
end

local function setPrice(self)
    local order = self.currentOrder
    local owned = order and unlocked(rowFor(CS.PassOrderUserData.Instance, order.id)) or false
    if self.normalPassBuyImgObj then self.normalPassBuyImgObj:SetActive(owned) end
    if self.deluxPassBuyImgObj then self.deluxPassBuyImgObj:SetActive(owned) end
    if owned then return end
    local t = self.normalPassBuyPrice_Tex
    if t then t.text = "钻石 " .. PRICE end
    local t2 = self.deluxePassBtn_BuyPrice_Tex
    if t2 then t2.text = "钻石 " .. PRICE end
end

local function showPurchase()
    local data = CS.PassGetItemData()
    data.normalPay = true
    CS.GameData.queuePerformance:Enqueue(CS.Performance(data))
    CS.UIManager.Instance:DequeuePerformance()
end

local function refresh(self, bpId, purchased)
    protect('top', function() CS.CommonTopController.TriggerRefershResourceEvent() end)
    local page = CS.UnityEngine.Object.FindObjectOfType(typeof(CS.PassOrderController))
    if not page or not page.currentOrder or page.currentOrder.id ~= bpId then return end
    local visible = protect('visible', function()
        return page.buyPassController == self and self.gameObject.activeInHierarchy
    end)
    if visible then
        protect('price', function() self:RefreshPriceLabel() end)
        protect('badge', function() setPrice(self) end)
        protect('close', function() page:Hidden() end)
    end
    protect('list', function() page:RefreshListUI() end)
    protect('claim', function() page:RefreshGetAllBtnStatus(true) end)
    if visible and purchased then protect('purchase', showPurchase) end
end

local function buy(self)
    local user, info = CS.PassOrderUserData.Instance, CS.GameData.userInfo
    local order = user:HasActivePassOrder()
    if not order or not info or not self.currentOrder or self.currentOrder.id ~= order.id then return end
    local bpId = order.id
    local row = rowFor(user, bpId)
    if not row or row.isExpired then return end
    if unlocked(row) then setPrice(self) return end

    local create = xlua.get_generic_method(CS.ConnectionController, 'CreateConnection')(CS.RequestGetBonus)
    create(CS.RequestGetBonus(bpId, 99, 1, nil), function(req)
        protect('confirm', function()
            if CS.PassOrderUserData.Instance ~= user or CS.GameData.userInfo ~= info then return end
            local active = user:HasActivePassOrder()
            if not active or active.id ~= bpId or rowFor(user, bpId) ~= row
                or row.isExpired or unlocked(row) then return end
            local json = CS.ConnectionController.DecodeAndMapJson(req.text, true)
            if not json or not json:Contains('gf_bp') then return end
            if json:Contains('status') and json:GetValue('status').Int ~= 1 then return end
            local ack = json:GetValue('gf_bp')
            if not ack:Contains('battlepass_id') or not ack:Contains('gem')
                or not ack:Contains('purchased') or ack:GetValue('battlepass_id').Int ~= bpId then return end
            local gem = ack:GetValue('gem').Int
            local first = ack:GetValue('purchased').Int
            if gem < 0 or (first ~= 0 and first ~= 1) then return end
            -- 只同步当期解锁和扣后余额。领奖列表与奖包仍由原生领取路径处理。
            row.extraBonus = 1
            protect('balance', function() if info.gem ~= gem then info.gem = gem end end)
            refresh(self, bpId, first == 1)
        end)
    end)
end

local function myStart(self)
    self:Start()
    protect('price', function() setPrice(self) end)
    local function onClick() protect('buy', function() buy(self) end) end
    self.normalPassBuy_Btn.onClick:RemoveAllListeners()
    self.normalPassBuy_Btn:AddOnClick(onClick)
    self.deluxePassBtn_Buy_Btn.onClick:RemoveAllListeners()
    self.deluxePassBtn_Buy_Btn:AddOnClick(onClick)
end

util.hotfix_ex(CS.PassBuyPassBoxController, 'Start', myStart)
util.hotfix_ex(CS.PassOrderUserData, 'UnlockLevel', myUnlockLevel)

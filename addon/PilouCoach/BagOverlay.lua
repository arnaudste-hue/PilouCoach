-- PilouCoach : BagOverlay.lua
-- Overlay léger (+ / -) sur les icônes d'items dans les sacs.
-- Zéro dépendance dure : sacs natifs Blizzard + couche générique addons tiers.

local SHOW_NEGATIVE = true
local MIN_UPGRADE_PCT = 0.5
local BADGE_SIZE = 14
local OVERLAY_ANCHOR = "BOTTOMRIGHT"
local OVERLAY_OFFSET_X = -2
local OVERLAY_OFFSET_Y = 2
local MAX_SCAN_DEPTH = 7

local overlayCache = setmetatable({}, { __mode = "k" })
local hookedFrames = setmetatable({}, { __mode = "k" })

local lastScanStats = {
    detected = 0,
    resolved = 0,
    shown = 0,
    roots = {},
}

local function BuildBagIconMap()
    local map = {}
    local ambiguous = {}
    local numBags = (C_Container and C_Container.GetContainerNumBags) and C_Container.GetContainerNumBags() or 4
    for bag = 0, numBags do
        local numSlots = (C_Container and C_Container.GetContainerNumSlots) and (C_Container.GetContainerNumSlots(bag) or 0) or 0
        for slot = 1, numSlots do
            local info = C_Container.GetContainerItemInfo(bag, slot)
            if info and info.iconFileID and info.itemID then
                local existing = map[info.iconFileID]
                if not existing then
                    map[info.iconFileID] = info.itemID
                elseif existing ~= info.itemID then
                    ambiguous[info.iconFileID] = true
                end
            end
        end
    end
    for iconID in pairs(ambiguous) do
        map[iconID] = nil
    end
    return map
end

local function GetButtonIconTexture(button)
    if type(button) ~= "table" then
        return nil
    end
    local direct = button.icon
        or button.Icon
        or button.IconTexture
        or button.NormalTexture
        or button.EL_MainBagFrameIconTexture
        or button.EL_MainBagFrameIconQuadTexture
    if direct then
        return direct
    end
    if type(button.GetRegions) == "function" then
        local ok, regions = pcall(function() return { button:GetRegions() } end)
        if ok and regions then
            for i = 1, #regions do
                local region = regions[i]
                if region and type(region.GetName) == "function" then
                    local rName = region:GetName()
                    if type(rName) == "string" and (rName:find("IconTexture", 1, true) or rName:find("IconQuadTexture", 1, true)) then
                        return region
                    end
                end
            end
        end
    end
    return nil
end

local function ExtractItemIDFromLink(link)
    if type(link) ~= "string" then
        return nil
    end
    local idStr = link:match("item:(%d+)")
    if idStr then
        return tonumber(idStr)
    end
    if C_Item and type(C_Item.GetItemInfoInstant) == "function" then
        local id = C_Item.GetItemInfoInstant(link)
        if type(id) == "number" and id > 0 then
            return id
        end
    end
    return nil
end

local function IsAddOnLoadedSafe(addonName)
    if C_AddOns and type(C_AddOns.IsAddOnLoaded) == "function" then
        return C_AddOns.IsAddOnLoaded(addonName)
    end
    if type(IsAddOnLoaded) == "function" then
        return IsAddOnLoaded(addonName)
    end
    return false
end

local function IsValidBagAndSlot(bagID, slotID)
    return type(bagID) == "number"
        and type(slotID) == "number"
        and bagID >= 0
        and slotID >= 1
end

local function GetContainerItemIDSafe(bagID, slotID)
    if not IsValidBagAndSlot(bagID, slotID) then
        return nil
    end
    if C_Container and type(C_Container.GetContainerItemID) == "function" then
        return C_Container.GetContainerItemID(bagID, slotID)
    end
    return nil
end

--- Tente de résoudre (bagID, slotID, itemID) de façon générique pour n'importe quel bouton de sac.
local function ResolveBagSlot(button)
    if type(button) ~= "table" then
        return nil, nil, nil
    end

    -- 1. Méthodes standard Blizzard (ItemButtonMixin / ContainerFrameItemButtonMixin)
    if type(button.GetBagID) == "function" and type(button.GetID) == "function" then
        local okBag, bagID = pcall(button.GetBagID, button)
        local okSlot, slotID = pcall(button.GetID, button)
        if okBag and okSlot and IsValidBagAndSlot(bagID, slotID) then
            local itemID = GetContainerItemIDSafe(bagID, slotID)
            return bagID, slotID, itemID
        end
    end

    -- 2. Champs directs (addons tiers : bagID / slotID)
    local bagID = button.bagID
    local slotID = button.slotID
    if IsValidBagAndSlot(bagID, slotID) then
        local itemID = GetContainerItemIDSafe(bagID, slotID)
        return bagID, slotID, itemID
    end

    -- 3. Fallback classique : parent:GetID() pour bagID, button:GetID() pour slotID
    if type(button.GetParent) == "function" and type(button.GetID) == "function" then
        local parent = button:GetParent()
        if parent and type(parent.GetID) == "function" then
            local okBag, pBagID = pcall(parent.GetID, parent)
            local okSlot, bSlotID = pcall(button.GetID, button)
            if okBag and okSlot and IsValidBagAndSlot(pBagID, bSlotID) then
                local itemID = GetContainerItemIDSafe(pBagID, bSlotID)
                return pBagID, bSlotID, itemID
            end
        end
    end

    return nil, nil, nil
end

local function ResolveItemIDFallback(button, iconMap)
    if type(button) ~= "table" then
        return nil
    end

    -- a) Champs directs exposés par l'addon tiers
    if type(button.itemID) == "number" and button.itemID > 0 then
        return button.itemID
    end
    if type(button.GetItemID) == "function" then
        local ok, id = pcall(button.GetItemID, button)
        if ok and type(id) == "number" and id > 0 then
            return id
        end
    end

    local link = button.hyperlink or button.itemLink
    if not link and type(button.GetItemLink) == "function" then
        local ok, gotLink = pcall(button.GetItemLink, button)
        if ok and type(gotLink) == "string" then
            link = gotLink
        end
    end
    local fromLink = ExtractItemIDFromLink(link)
    if fromLink then
        return fromLink
    end

    -- b) Correspondance d'icône/texture (dernier recours, si unique dans les sacs)
    if iconMap then
        local texObj = GetButtonIconTexture(button)
        if texObj and type(texObj.GetTexture) == "function" then
            local ok, texID = pcall(texObj.GetTexture, texObj)
            if ok and texID and iconMap[texID] then
                return iconMap[texID]
            end
        end
    end

    return nil
end

local function GetOrCreateOverlay(button, createIfMissing)
    local entry = overlayCache[button]
    if entry then
        if type(button.GetFrameLevel) == "function" then
            entry.holder:SetFrameLevel((button:GetFrameLevel() or 1) + 15)
        end
        if type(entry.bg.SetDrawLayer) == "function" then
            entry.bg:SetDrawLayer("OVERLAY", 4)
        end
        if type(entry.fs.SetDrawLayer) == "function" then
            entry.fs:SetDrawLayer("OVERLAY", 5)
        end
        return entry
    end
    if not createIfMissing then
        return nil
    end
    if type(CreateFrame) ~= "function" then
        return nil
    end

    local anchor = GetButtonIconTexture(button) or button
    local holder = CreateFrame("Frame", nil, button)
    holder:SetSize(BADGE_SIZE, BADGE_SIZE)
    holder:SetPoint(OVERLAY_ANCHOR, anchor, OVERLAY_ANCHOR, OVERLAY_OFFSET_X, OVERLAY_OFFSET_Y)
    if type(button.GetFrameStrata) == "function" then
        holder:SetFrameStrata(button:GetFrameStrata())
    end
    if type(button.GetFrameLevel) == "function" then
        holder:SetFrameLevel((button:GetFrameLevel() or 1) + 15)
    end
    holder:Hide()

    local bg = holder:CreateTexture(nil, "OVERLAY")
    if type(bg.SetDrawLayer) == "function" then
        bg:SetDrawLayer("OVERLAY", 4)
    end
    bg:SetTexture("Interface\\Buttons\\WHITE8x8")
    bg:SetAllPoints(holder)

    local mask
    if type(holder.CreateMaskTexture) == "function" and type(bg.AddMaskTexture) == "function" then
        mask = holder:CreateMaskTexture()
        mask:SetTexture("Interface\\CharacterFrame\\TempPortraitAlphaMask", "CLAMPTOBLACKADDITIVE", "CLAMPTOBLACKADDITIVE")
        mask:SetAllPoints(bg)
        bg:AddMaskTexture(mask)
    end

    local fs = holder:CreateFontString(nil, "OVERLAY")
    if type(fs.SetDrawLayer) == "function" then
        fs:SetDrawLayer("OVERLAY", 5)
    end
    fs:SetFont(STANDARD_TEXT_FONT or "Fonts\\FRIZQT__.TTF", 11, "")
    fs:SetTextColor(0, 0, 0, 1)
    fs:SetPoint("CENTER", holder, "CENTER", 0, 0)
    fs:SetJustifyH("CENTER")
    fs:SetJustifyV("MIDDLE")

    entry = { holder = holder, bg = bg, mask = mask, fs = fs }
    overlayCache[button] = entry
    return entry
end

local function GetButtonDebugName(button)
    if type(button) == "table" and type(button.GetName) == "function" then
        local ok, name = pcall(button.GetName, button)
        if ok and type(name) == "string" and name ~= "" then
            return name
        end
    end
    return "<anonyme>"
end

local function UpdateButtonOverlay(button, iconMap, stats)
    if not button then
        return
    end

    if stats then
        stats.detected = stats.detected + 1
    end

    local bagID, slotID, slotItemID = ResolveBagSlot(button)
    local itemID = slotItemID
    local fallbackItemID = nil
    local texID = nil
    local mapHit = nil

    if not itemID then
        fallbackItemID = ResolveItemIDFallback(button, iconMap)
        itemID = fallbackItemID
    end

    if stats and #stats.samples < 2 then
        local texObj = GetButtonIconTexture(button)
        if texObj and type(texObj.GetTexture) == "function" then
            local ok, t = pcall(texObj.GetTexture, texObj)
            if ok then
                texID = t
                if iconMap and texID then
                    mapHit = iconMap[texID]
                end
            end
        end
        stats.samples[#stats.samples + 1] = {
            name = GetButtonDebugName(button),
            bagID = bagID,
            slotID = slotID,
            slotItemID = slotItemID,
            fallbackItemID = fallbackItemID,
            texID = texID,
            mapHit = mapHit,
            hasIcon = texObj ~= nil,
            btnItemID = button.itemID,
        }
    end

    if stats and itemID then
        stats.resolved = stats.resolved + 1
    end

    local items = PilouCoachData and PilouCoachData.items
    local entry = (itemID and type(items) == "table") and items[itemID] or nil

    local symbol = nil
    local r, g, b = 1, 1, 1

    if type(entry) == "table" and entry.simulated == true and type(entry.deltaPct) == "number" then
        if entry.deltaPct >= MIN_UPGRADE_PCT then
            symbol = "+"
            r, g, b = 0.18, 0.80, 0.44
        elseif SHOW_NEGATIVE and entry.deltaPct <= -MIN_UPGRADE_PCT then
            symbol = "-"
            r, g, b = 0.91, 0.30, 0.24
        end
    end

    local overlay = GetOrCreateOverlay(button, symbol ~= nil)
    if not overlay then
        return
    end

    if symbol then
        overlay.bg:SetVertexColor(r, g, b, 1)
        overlay.fs:SetText(symbol)
        overlay.fs:SetTextColor(0, 0, 0, 1)
        overlay.holder:Show()
        if stats then
            stats.shown = stats.shown + 1
        end
    else
        overlay.holder:Hide()
    end
end

local function RefreshContainerFrame(frame, iconMap, stats)
    if not frame or not frame.IsShown or not frame:IsShown() then
        return
    end

    if type(frame.EnumerateValidItems) == "function" then
        local ok, iter, state, init = pcall(frame.EnumerateValidItems, frame)
        if ok and iter then
            for _, itemButton in iter, state, init do
                UpdateButtonOverlay(itemButton, iconMap, stats)
            end
            return
        end
    end

    if type(frame.GetChildren) == "function" then
        local children = { frame:GetChildren() }
        for i = 1, #children do
            UpdateButtonOverlay(children[i], iconMap, stats)
        end
    end
end

local function HookBlizzardFrame(frame)
    if not frame or hookedFrames[frame] then
        return
    end
    hookedFrames[frame] = true

    if type(frame.UpdateItems) == "function" then
        hooksecurefunc(frame, "UpdateItems", function(self)
            RefreshContainerFrame(self)
        end)
    end
    if type(frame.HookScript) == "function" then
        frame:HookScript("OnShow", function(self)
            RefreshContainerFrame(self)
        end)
    end
end

local function RefreshBlizzardBags(iconMap, stats)
    if ContainerFrameCombinedBags then
        HookBlizzardFrame(ContainerFrameCombinedBags)
        if ContainerFrameCombinedBags.IsShown and ContainerFrameCombinedBags:IsShown() then
            if stats then
                stats.roots[#stats.roots + 1] = "ContainerFrameCombinedBags"
            end
            RefreshContainerFrame(ContainerFrameCombinedBags, iconMap, stats)
        end
    end

    if ContainerFrameContainer and type(ContainerFrameContainer.ContainerFrames) == "table" then
        for i, frame in ipairs(ContainerFrameContainer.ContainerFrames) do
            if frame then
                HookBlizzardFrame(frame)
                if frame.IsShown and frame:IsShown() then
                    if stats then
                        local fname = (type(frame.GetName) == "function" and frame:GetName()) or ("ContainerFrames[" .. i .. "]")
                        stats.roots[#stats.roots + 1] = fname
                    end
                    RefreshContainerFrame(frame, iconMap, stats)
                end
            end
        end
    else
        local maxFrames = NUM_CONTAINER_FRAMES or 13
        for i = 1, maxFrames do
            local name = "ContainerFrame" .. i
            local frame = _G[name]
            if frame then
                HookBlizzardFrame(frame)
                if frame.IsShown and frame:IsShown() then
                    if stats then
                        stats.roots[#stats.roots + 1] = name
                    end
                    RefreshContainerFrame(frame, iconMap, stats)
                end
            end
        end
    end
end

-- Couche générique pour addons de sacs tiers (aucune dépendance dure)
local THIRD_PARTY_ADDONS = {
    {
        name = "EllesmereUI",
        globals = { "EL_MainBagFrame_ScrollFrame", "EL_MainBagFrame", "EllesmereUIBagsFrame", "EllesmereUI_BagFrame" },
        prefixes = { "EL_MainBagFrame", "Ellesmere" },
    },
    {
        name = "BetterBags",
        globals = { "BetterBagsBagBackpack", "BetterBagsBagBank" },
        prefixes = { "BetterBags" },
    },
    {
        name = "Baganator",
        globals = { "Baganator_CategoryViewBackpackViewFrame", "Baganator_SingleViewBackpackViewFrame" },
        prefixes = { "Baganator_" },
    },
    {
        name = "ElvUI",
        globals = { "ElvUI_ContainerFrame" },
        prefixes = { "ElvUI_ContainerFrame" },
    },
}

local function IsCandidateItemFrame(frame)
    if type(frame) ~= "table" then
        return false
    end
    if GetButtonIconTexture(frame) ~= nil then
        return true
    end
    if type(frame.IsObjectType) == "function" and frame:IsObjectType("Button") then
        return true
    end
    return false
end

local function ScanFrameTree(frame, depth, visited, iconMap, stats)
    if not frame or depth > MAX_SCAN_DEPTH or visited[frame] then
        return
    end
    visited[frame] = true

    if type(frame.IsShown) == "function" and not frame:IsShown() then
        return
    end

    if IsCandidateItemFrame(frame) then
        UpdateButtonOverlay(frame, iconMap, stats)
    end

    if type(frame.GetScrollChild) == "function" then
        local ok, scrollChild = pcall(frame.GetScrollChild, frame)
        if ok and scrollChild then
            ScanFrameTree(scrollChild, depth + 1, visited, iconMap, stats)
        end
    end

    if type(frame.GetChildren) == "function" then
        local children = { frame:GetChildren() }
        for i = 1, #children do
            ScanFrameTree(children[i], depth + 1, visited, iconMap, stats)
        end
    end
end

local function MatchesAnyPrefix(key, prefixes)
    if not prefixes then
        return false
    end
    for i = 1, #prefixes do
        local prefix = prefixes[i]
        if key:sub(1, #prefix) == prefix then
            return true
        end
    end
    return false
end

local function RefreshThirdPartyBags(iconMap, stats)
    local visited = {}

    for _, spec in ipairs(THIRD_PARTY_ADDONS) do
        local addonLoaded = IsAddOnLoadedSafe(spec.name)
        local hasKnownGlobal = false
        for _, globalName in ipairs(spec.globals) do
            if type(_G[globalName]) == "table" then
                hasKnownGlobal = true
                break
            end
        end

        if addonLoaded or hasKnownGlobal then
            local foundAny = false
            for _, globalName in ipairs(spec.globals) do
                local root = _G[globalName]
                if type(root) == "table" and type(root.IsShown) == "function" then
                    local ok, shown = pcall(root.IsShown, root)
                    if ok and shown then
                        if stats then
                            stats.roots[#stats.roots + 1] = globalName
                        end
                        ScanFrameTree(root, 0, visited, iconMap, stats)
                        foundAny = true
                    end
                end
            end

            -- Fallback par préfixe global si l'addon utilise des noms dynamiques
            if not foundAny and spec.prefixes then
                for key, val in pairs(_G) do
                    if type(key) == "string" and MatchesAnyPrefix(key, spec.prefixes) then
                        if type(val) == "table" and type(val.IsShown) == "function" and type(val.GetChildren) == "function" then
                            local ok, shown = pcall(val.IsShown, val)
                            if ok and shown then
                                if stats then
                                    stats.roots[#stats.roots + 1] = key
                                end
                                ScanFrameTree(val, 0, visited, iconMap, stats)
                            end
                        end
                    end
                end
            end
        end
    end
end

local function CountTableKeys(tbl)
    local n = 0
    if type(tbl) == "table" then
        for _ in pairs(tbl) do
            n = n + 1
        end
    end
    return n
end

local function RefreshAllBags()
    local iconMap = BuildBagIconMap()
    local stats = {
        detected = 0,
        resolved = 0,
        shown = 0,
        roots = {},
        samples = {},
        iconMapCount = CountTableKeys(iconMap),
    }
    RefreshBlizzardBags(iconMap, stats)
    RefreshThirdPartyBags(iconMap, stats)
    lastScanStats = stats
    return stats
end

local function ScheduleRefreshAllBags()
    if type(RunNextFrame) == "function" then
        RunNextFrame(RefreshAllBags)
    elseif C_Timer and type(C_Timer.After) == "function" then
        C_Timer.After(0, RefreshAllBags)
    else
        RefreshAllBags()
    end
end

-- Hooks EllesmereUI inspirés de KeystoneLoot (sans dépendance dure)
local hookedEllesmereMethods = {}

local function HookMethodOnce(key, target, methodName)
    if hookedEllesmereMethods[key] then
        return
    end
    if type(target) == "table" and type(target[methodName]) == "function" then
        hookedEllesmereMethods[key] = true
        hooksecurefunc(target, methodName, function(self)
            local fn = function()
                local iconMap = BuildBagIconMap()
                if type(self) == "table" and type(self.GetChildren) == "function" then
                    ScanFrameTree(self, 0, {}, iconMap, nil)
                end
                RefreshAllBags()
            end
            if type(RunNextFrame) == "function" then
                RunNextFrame(fn)
            elseif C_Timer and type(C_Timer.After) == "function" then
                C_Timer.After(0, fn)
            else
                fn()
            end
        end)
    end
end

local function HookEllesmereUI()
    HookMethodOnce("EUI_Bags.RefreshInventory", _G["EUI_Bags"], "RefreshInventory")
    HookMethodOnce("EUI_BagsReagent.RefreshInventory", _G["EUI_BagsReagent"], "RefreshInventory")
    HookMethodOnce("EUI_BankFrame.RefreshBank", _G["EUI_BankFrame"], "RefreshBank")
end

local function RegisterEllesmereAddOnCallbacks()
    local targets = { "EllesmereUIBags", "EUIStandaloneBags" }
    for _, addonName in ipairs(targets) do
        if EventUtil and type(EventUtil.ContinueOnAddOnLoaded) == "function" then
            pcall(EventUtil.ContinueOnAddOnLoaded, addonName, function()
                HookEllesmereUI()
                ScheduleRefreshAllBags()
            end)
        elseif IsAddOnLoadedSafe(addonName) then
            HookEllesmereUI()
        end
    end
end

RegisterEllesmereAddOnCallbacks()

-- Événements & hooks d'ouverture des sacs
local overlayFrame = CreateFrame("Frame")
overlayFrame:RegisterEvent("PLAYER_LOGIN")
overlayFrame:RegisterEvent("BAG_UPDATE_DELAYED")
pcall(overlayFrame.RegisterEvent, overlayFrame, "BAG_OPEN")

overlayFrame:SetScript("OnEvent", function(_, event)
    if event == "PLAYER_LOGIN" then
        HookEllesmereUI()
        RefreshBlizzardBags()
        if type(OpenAllBags) == "function" then
            hooksecurefunc("OpenAllBags", ScheduleRefreshAllBags)
        end
        if type(ToggleAllBags) == "function" then
            hooksecurefunc("ToggleAllBags", ScheduleRefreshAllBags)
        end
        if type(ToggleBag) == "function" then
            hooksecurefunc("ToggleBag", ScheduleRefreshAllBags)
        end
        if type(OpenBag) == "function" then
            hooksecurefunc("OpenBag", ScheduleRefreshAllBags)
        end
    elseif event == "BAG_UPDATE_DELAYED" or event == "BAG_OPEN" then
        HookEllesmereUI()
        ScheduleRefreshAllBags()
    end
end)

local function DescribeGlobalFrame(name)
    local val = _G[name]
    if val == nil then
        return "nil"
    end
    if type(val) == "table" and type(val.IsShown) == "function" then
        local ok, shown = pcall(val.IsShown, val)
        if ok then
            return shown and "ok(shown)" or "ok(hidden)"
        end
    end
    return type(val)
end

-- Commande de diagnostic sans /fstack
SLASH_PILOUCOACHOVERLAY1 = "/pcooverlay"
SlashCmdList["PILOUCOACHOVERLAY"] = function(msg)
    local cmd = (msg or ""):gsub("^%s+", ""):gsub("%s+$", ""):lower()
    if cmd == "debug" then
        local ok, err = pcall(function()
            HookEllesmereUI()
            local stats = RefreshAllBags()
            local rootsStr = #stats.roots > 0 and table.concat(stats.roots, ", ") or "aucune frame visible"
            print(string.format(
                "|cff00ff88PilouCoach BagOverlay|r detectes=%d | resolus=%d | affiches=%d | iconMap=%d | roots=[%s]",
                stats.detected,
                stats.resolved,
                stats.shown,
                stats.iconMapCount or 0,
                rootsStr
            ))
            print(string.format(
                "  globals: EUI_Bags=%s | EUI_BagsReagent=%s | EUI_BankFrame=%s | EL_MainBagFrame=%s",
                DescribeGlobalFrame("EUI_Bags"),
                DescribeGlobalFrame("EUI_BagsReagent"),
                DescribeGlobalFrame("EUI_BankFrame"),
                DescribeGlobalFrame("EL_MainBagFrame")
            ))
            for i, s in ipairs(stats.samples) do
                print(string.format(
                    "  [%d] %s | hasIcon=%s | ResolveBagSlot=(%s,%s,%s) | fallback=%s | texID=%s | mapHit=%s | btn.itemID=%s",
                    i,
                    tostring(s.name),
                    tostring(s.hasIcon),
                    tostring(s.bagID),
                    tostring(s.slotID),
                    tostring(s.slotItemID),
                    tostring(s.fallbackItemID),
                    tostring(s.texID),
                    tostring(s.mapHit),
                    tostring(s.btnItemID)
                ))
            end
        end)
        if not ok then
            print("|cffff4444PilouCoach BagOverlay ERREUR|r " .. tostring(err))
        end
    else
        print("|cff00ff88PilouCoach BagOverlay|r Usage : /pcooverlay debug")
    end
end

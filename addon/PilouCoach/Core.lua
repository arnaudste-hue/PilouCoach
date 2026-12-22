PilouCoachDB = PilouCoachDB or { strat = "default", loot = {}, uiShown = true, lang = "auto" }
PilouCoachCharDB = PilouCoachCharDB or { bags = {}, updatedAt = 0 }
PilouCoachData = PilouCoachData or { generatedAt = 0, meta = { mode = "passthrough", generatedAt = "" }, debrief = "", items = {} }

local STRAT_ORDER = { "default", "test", "st", "aoe" }
local PLAYER_NAME = PilouCoachDB.player or "Pilou"

local LOCALES = {
    fr = {
        start_log = "Start Log",
        stop_log = "Stop Log",
        scan_bags = "Scan Sacs",
        reload_ui = "Reload UI",
        strat_fmt = "Strat: %s",
        bags_fmt = "Sacs: %d",
        last_pull_none = "Dernier pull : —",
        debrief_none = "Coach : —",
        debrief_fmt = "Coach : %s",
        auto_log = "|cff00ff88PilouCoach|r Auto-combatlog active sur poteau.",
        scan_done = "|cff00ff88PilouCoach|r Sacs scannes : %d item(s) simulables.",
        scan_reload = "|cff00ff88PilouCoach|r Sacs scannes (%d items). Fais /reload pour ecrire SavedVariables.",
        strat_msg = "|cff00ff88PilouCoach|r Strat (%s) : %s",
        tooltip_simc = "PilouCoach SimC: %s%.2f%%",
        tooltip_nosim = "PilouCoach : pas de sim (ilvl %d)",
        lang_msg = "|cff00ff88PilouCoach|r Langue : %s",
        help = "|cff00ff88PilouCoach|r Commandes : /pc ui | /pc log | /pc strat <nom> | /pc scan | /pc lang fr|en|auto",
    },
    en = {
        start_log = "Start Log",
        stop_log = "Stop Log",
        scan_bags = "Scan Bags",
        reload_ui = "Reload UI",
        strat_fmt = "Strat: %s",
        bags_fmt = "Bags: %d",
        last_pull_none = "Last pull: —",
        debrief_none = "Coach: —",
        debrief_fmt = "Coach: %s",
        auto_log = "|cff00ff88PilouCoach|r Auto-combatlog enabled on dummy.",
        scan_done = "|cff00ff88PilouCoach|r Bags scanned: %d simulatable item(s).",
        scan_reload = "|cff00ff88PilouCoach|r Bags scanned (%d items). Run /reload to flush SavedVariables.",
        strat_msg = "|cff00ff88PilouCoach|r Strat (%s): %s",
        tooltip_simc = "PilouCoach SimC: %s%.2f%%",
        tooltip_nosim = "PilouCoach: not simulated (ilvl %d)",
        lang_msg = "|cff00ff88PilouCoach|r Language: %s",
        help = "|cff00ff88PilouCoach|r Commands: /pc ui | /pc log | /pc strat <name> | /pc scan | /pc lang fr|en|auto",
    },
}

local function ActiveLang()
    local pref = (PilouCoachDB.lang or "auto"):lower()
    if pref == "fr" or pref == "en" then
        return pref
    end
    local gameLocale = GetLocale and GetLocale() or "enUS"
    if type(gameLocale) == "string" and gameLocale:sub(1, 2):lower() == "fr" then
        return "fr"
    end
    return "en"
end

local function L(key)
    local tbl = LOCALES[ActiveLang()] or LOCALES.en
    return tbl[key] or key
end

local function SyncClientContext()
    if GetLocale then
        PilouCoachCharDB.locale = GetLocale()
    end
    if GetInstanceInfo then
        local _, instanceType, difficultyID = GetInstanceInfo()
        PilouCoachCharDB.instanceType = instanceType or "none"
        PilouCoachCharDB.difficultyID = difficultyID or 0
    end
end

local CLASS_ARMOR_TYPE = {
    MAGE = 1,
    PRIEST = 1,
    WARLOCK = 1,
    ROGUE = 2,
    MONK = 2,
    DRUID = 2,
    DEMONHUNTER = 2,
    HUNTER = 3,
    SHAMAN = 3,
    EVOKER = 3,
    WARRIOR = 4,
    PALADIN = 4,
    DEATHKNIGHT = 4,
}

local ARMOR_EXEMPT_EQUIP_LOC = {
    INVTYPE_CLOAK = true,
    INVTYPE_NECK = true,
    INVTYPE_FINGER = true,
    INVTYPE_TRINKET = true,
    INVTYPE_HOLDABLE = true,
}

local function ResolvePlayerName()
    local name, realm = UnitFullName("player")
    if not name or name == "" then
        name = UnitName("player") or PLAYER_NAME
    end
    if not realm or realm == "" then
        if GetNormalizedRealmName then
            realm = GetNormalizedRealmName()
        end
        if (not realm or realm == "") and GetRealmName then
            realm = (GetRealmName() or ""):gsub("%s+", "")
        end
    end
    if realm and realm ~= "" then
        PLAYER_NAME = name .. "-" .. realm
    else
        PLAYER_NAME = name
    end
    PilouCoachDB.player = PLAYER_NAME
    return PLAYER_NAME
end

local function CountTableEntries(tbl)
    if type(tbl) ~= "table" then
        return 0
    end
    local count = 0
    for _ in pairs(tbl) do
        count = count + 1
    end
    return count
end

local function FormatCompactNumber(value)
    if type(value) ~= "number" then
        return "0"
    end
    local absVal = math.abs(value)
    if absVal >= 1000000 then
        return string.format("%.2fM", value / 1000000)
    elseif absVal >= 1000 then
        return string.format("%.1fk", value / 1000)
    end
    return string.format("%.0f", value)
end

local function ApplyFlatBackdrop(widget, bgR, bgG, bgB, bgA, borderR, borderG, borderB, borderA)
    if not widget.SetBackdrop then
        return
    end
    widget:SetBackdrop({
        bgFile = "Interface\\Buttons\\WHITE8x8",
        edgeFile = "Interface\\Buttons\\WHITE8x8",
        edgeSize = 1,
        insets = { left = 0, right = 0, top = 0, bottom = 0 },
    })
    widget:SetBackdropColor(bgR, bgG, bgB, bgA)
    widget:SetBackdropBorderColor(borderR, borderG, borderB, borderA)
end

local function CreateFlatButton(parent, width, height, text)
    local btn = CreateFrame("Button", nil, parent, "BackdropTemplate")
    btn:SetSize(width, height)
    ApplyFlatBackdrop(btn, 0.11, 0.13, 0.17, 0.94, 0.24, 0.28, 0.34, 0.90)

    local label = btn:CreateFontString(nil, "OVERLAY")
    label:SetFont(STANDARD_TEXT_FONT, 10, "")
    label:SetPoint("CENTER", 0, 0)
    label:SetTextColor(0.92, 0.94, 0.97, 1)
    label:SetText(text)
    btn.label = label

    btn:SetScript("OnEnter", function(self)
        self:SetBackdropColor(0.17, 0.20, 0.26, 0.98)
        self:SetBackdropBorderColor(0.38, 0.48, 0.58, 0.95)
    end)
    btn:SetScript("OnLeave", function(self)
        self:SetBackdropColor(0.11, 0.13, 0.17, 0.94)
        self:SetBackdropBorderColor(0.24, 0.28, 0.34, 0.90)
    end)
    btn:SetScript("OnMouseDown", function(self)
        self:SetBackdropColor(0.08, 0.10, 0.13, 0.98)
    end)
    btn:SetScript("OnMouseUp", function(self)
        self:SetBackdropColor(0.17, 0.20, 0.26, 0.98)
    end)
    return btn
end

local miniUI
local UpdateMiniUI

local function ScanBags()
    local playerClass = PilouCoachCharDB.class
    if (not playerClass or playerClass == "") and UnitClass then
        local _, classToken = UnitClass("player")
        if type(classToken) == "string" and classToken ~= "" then
            playerClass = classToken
            PilouCoachCharDB.class = playerClass
        end
    end
    local allowedArmorSubclass = playerClass and CLASS_ARMOR_TYPE[playerClass] or nil

    local seen = {}
    local numBags = (C_Container and C_Container.GetContainerNumBags) and C_Container.GetContainerNumBags() or 4
    for bag = 0, numBags do
        local numSlots = C_Container.GetContainerNumSlots(bag) or 0
        for slot = 1, numSlots do
            local info = C_Container.GetContainerItemInfo(bag, slot)
            if info and info.itemID then
                local _, _, _, equipLoc, _, classID, subclassID = C_Item.GetItemInfoInstant(info.itemID)
                if classID == 2 or classID == 4 then
                    local keep = true
                    if classID == 4 and allowedArmorSubclass and not ARMOR_EXEMPT_EQUIP_LOC[equipLoc] then
                        if type(subclassID) == "number" and subclassID >= 1 and subclassID <= 4 and subclassID ~= allowedArmorSubclass then
                            keep = false
                        end
                    end
                    if keep then
                        local ilvl = 0
                        if ItemLocation and ItemLocation.CreateFromBagAndSlot and C_Item.GetCurrentItemLevel then
                            local loc = ItemLocation:CreateFromBagAndSlot(bag, slot)
                            if loc and loc:IsValid() then
                                ilvl = C_Item.GetCurrentItemLevel(loc) or 0
                            end
                        end
                        if ilvl > 0 then
                            local prev = seen[info.itemID]
                            local prevIlvl = 0
                            if type(prev) == "table" then
                                prevIlvl = type(prev.ilvl) == "number" and prev.ilvl or 0
                            elseif type(prev) == "number" then
                                prevIlvl = prev
                            end
                            if ilvl > prevIlvl then
                                seen[info.itemID] = {
                                    ilvl = ilvl,
                                    equipLoc = (type(equipLoc) == "string" and equipLoc) or "",
                                }
                            end
                        end
                    end
                end
            end
        end
    end
    PilouCoachCharDB.bags = seen
    PilouCoachCharDB.updatedAt = time()
    SyncClientContext()
    if UpdateMiniUI then
        UpdateMiniUI()
    end
    return CountTableEntries(seen)
end

local function CycleStrat()
    local current = (PilouCoachDB.strat or "default"):lower()
    local nextIndex = 1
    for i, name in ipairs(STRAT_ORDER) do
        if name == current then
            nextIndex = (i % #STRAT_ORDER) + 1
            break
        end
    end
    PilouCoachDB.strat = STRAT_ORDER[nextIndex]
    print(string.format(L("strat_msg"), PLAYER_NAME, PilouCoachDB.strat))
    if UpdateMiniUI then
        UpdateMiniUI()
    end
end

local function RestoreMiniUIPosition()
    if not miniUI then
        return
    end
    miniUI:ClearAllPoints()
    local pos = PilouCoachDB.uiPos
    if type(pos) == "table" and pos.point and pos.relativePoint and type(pos.x) == "number" and type(pos.y) == "number" then
        miniUI:SetPoint(pos.point, UIParent, pos.relativePoint, pos.x, pos.y)
    else
        miniUI:SetPoint("TOPRIGHT", UIParent, "TOPRIGHT", -24, -220)
    end
end

local function BuildMiniUI()
    if miniUI then
        return miniUI
    end

    local ui = CreateFrame("Frame", "PilouCoachMiniUI", UIParent, "BackdropTemplate")
    ui:SetSize(268, 118)
    ui:SetFrameStrata("LOW")
    ui:SetClampedToScreen(true)
    ui:SetMovable(true)
    ui:EnableMouse(true)
    ui:RegisterForDrag("LeftButton")
    ApplyFlatBackdrop(ui, 0.05, 0.06, 0.08, 0.88, 0.22, 0.25, 0.30, 0.90)

    ui:SetScript("OnDragStart", function(self)
        self:StartMoving()
    end)
    ui:SetScript("OnDragStop", function(self)
        self:StopMovingOrSizing()
        local point, _, relativePoint, x, y = self:GetPoint(1)
        if point and relativePoint then
            PilouCoachDB.uiPos = {
                point = point,
                relativePoint = relativePoint,
                x = math.floor(x + 0.5),
                y = math.floor(y + 0.5),
            }
        end
    end)

    -- Header
    local title = ui:CreateFontString(nil, "OVERLAY")
    title:SetFont(STANDARD_TEXT_FONT, 11, "")
    title:SetPoint("TOPLEFT", 8, -7)
    title:SetTextColor(0.90, 0.94, 0.98, 1)
    title:SetText("PilouCoach")

    local statusText = ui:CreateFontString(nil, "OVERLAY")
    statusText:SetFont(STANDARD_TEXT_FONT, 10, "")
    statusText:SetPoint("LEFT", title, "RIGHT", 6, 0)
    ui.statusText = statusText

    local closeBtn = CreateFlatButton(ui, 18, 16, "x")
    closeBtn:SetPoint("TOPRIGHT", -5, -5)
    closeBtn:SetScript("OnClick", function()
        PilouCoachDB.uiShown = false
        ui:Hide()
    end)

    -- Subtle divider line
    local divider = ui:CreateTexture(nil, "ARTWORK")
    divider:SetHeight(1)
    divider:SetPoint("TOPLEFT", 6, -24)
    divider:SetPoint("TOPRIGHT", -6, -24)
    divider:SetColorTexture(0.22, 0.25, 0.30, 0.65)

    -- Row 1: Log controls + Bags
    local logToggleBtn = CreateFlatButton(ui, 78, 22, "Start Log")
    logToggleBtn:SetPoint("TOPLEFT", 8, -30)
    logToggleBtn:SetScript("OnClick", function()
        if not LoggingCombat then
            return
        end
        local active = LoggingCombat()
        LoggingCombat(not active)
        UpdateMiniUI()
    end)
    ui.logToggleBtn = logToggleBtn

    local scanBtn = CreateFlatButton(ui, 80, 22, L("scan_bags"))
    scanBtn:SetPoint("LEFT", logToggleBtn, "RIGHT", 4, 0)
    scanBtn:SetScript("OnClick", function()
        local count = ScanBags()
        print(string.format(L("scan_done"), count))
    end)
    ui.scanBtn = scanBtn

    local reloadBtn = CreateFlatButton(ui, 74, 22, L("reload_ui"))
    reloadBtn:SetPoint("LEFT", scanBtn, "RIGHT", 4, 0)
    reloadBtn:SetScript("OnClick", function()
        ScanBags()
        ReloadUI()
    end)
    ui.reloadBtn = reloadBtn

    -- Row 2: Strat cycle + bag count
    local stratBtn = CreateFlatButton(ui, 120, 20, "Strat: default")
    stratBtn:SetPoint("TOPLEFT", 8, -56)
    stratBtn:SetScript("OnClick", function()
        CycleStrat()
    end)
    ui.stratBtn = stratBtn

    local bagCountText = ui:CreateFontString(nil, "OVERLAY")
    bagCountText:SetFont(STANDARD_TEXT_FONT, 10, "")
    bagCountText:SetPoint("RIGHT", -8, -66)
    bagCountText:SetPoint("TOP", ui, "TOP", 0, -61)
    bagCountText:SetTextColor(0.68, 0.74, 0.82, 1)
    bagCountText:SetText("Sacs: 0")
    ui.bagCountText = bagCountText

    -- Row 3: Last pull summary
    local pullText = ui:CreateFontString(nil, "OVERLAY")
    pullText:SetFont(STANDARD_TEXT_FONT, 9, "")
    pullText:SetPoint("BOTTOMLEFT", 8, 22)
    pullText:SetPoint("BOTTOMRIGHT", -8, 22)
    pullText:SetJustifyH("LEFT")
    pullText:SetWordWrap(false)
    pullText:SetTextColor(0.76, 0.81, 0.88, 1)
    pullText:SetText(L("last_pull_none"))
    ui.pullText = pullText

    -- Row 4: Compact debrief synced from Data.lua
    local debriefText = ui:CreateFontString(nil, "OVERLAY")
    debriefText:SetFont(STANDARD_TEXT_FONT, 8.5, "")
    debriefText:SetPoint("BOTTOMLEFT", 8, 8)
    debriefText:SetPoint("BOTTOMRIGHT", -8, 8)
    debriefText:SetJustifyH("LEFT")
    debriefText:SetWordWrap(false)
    debriefText:SetTextColor(0.55, 0.78, 0.96, 1)
    debriefText:SetText(L("debrief_none"))
    ui.debriefText = debriefText

    miniUI = ui
    RestoreMiniUIPosition()
    return ui
end

UpdateMiniUI = function()
    if not miniUI then
        return
    end
    local isLogging = LoggingCombat and LoggingCombat() or false
    if isLogging then
        miniUI.statusText:SetText("|cff00ff88ON|r")
        miniUI.logToggleBtn.label:SetText(L("stop_log"))
    else
        miniUI.statusText:SetText("|cffcc5555OFF|r")
        miniUI.logToggleBtn.label:SetText(L("start_log"))
    end
    if miniUI.scanBtn and miniUI.scanBtn.label then
        miniUI.scanBtn.label:SetText(L("scan_bags"))
    end
    if miniUI.reloadBtn and miniUI.reloadBtn.label then
        miniUI.reloadBtn.label:SetText(L("reload_ui"))
    end

    local bagCount = CountTableEntries(PilouCoachCharDB.bags)
    miniUI.bagCountText:SetText(string.format(L("bags_fmt"), bagCount))
    miniUI.stratBtn.label:SetText(string.format(L("strat_fmt"), PilouCoachDB.strat or "default"))

    local lp = PilouCoachData and PilouCoachData.lastPull
    if type(lp) == "table" and type(lp.dps) == "number" then
        local dur = type(lp.duration) == "number" and lp.duration or 0
        local gaps = type(lp.gaps) == "number" and lp.gaps or 0
        local deltaStr = ""
        if type(lp.deltaDpsPct) == "number" then
            local sign = lp.deltaDpsPct >= 0 and "+" or ""
            deltaStr = string.format(" (%s%.1f%%)", sign, lp.deltaDpsPct)
        end
        miniUI.pullText:SetText(string.format(
            "Pull: %s DPS%s | %.1fs | gaps:%d",
            FormatCompactNumber(lp.dps),
            deltaStr,
            dur,
            gaps
        ))
    else
        miniUI.pullText:SetText(L("last_pull_none"))
    end

    if miniUI.debriefText then
        local debrief = PilouCoachData and PilouCoachData.debrief
        if type(debrief) == "string" and debrief ~= "" then
            miniUI.debriefText:SetText(string.format(L("debrief_fmt"), debrief))
        else
            miniUI.debriefText:SetText(L("debrief_none"))
        end
    end
end

local function CheckDummyTarget()
    if not UnitExists("target") or UnitIsPlayer("target") then
        return
    end
    local name = (UnitName("target") or ""):lower()
    if name:find("dummy") or name:find("mannequin") or name:find("training") then
        if LoggingCombat and not LoggingCombat() then
            LoggingCombat(true)
            print(L("auto_log"))
        end
    end
end

local frame = CreateFrame("Frame")
frame:RegisterEvent("PLAYER_LOGIN")
frame:RegisterEvent("BAG_UPDATE_DELAYED")
frame:RegisterEvent("PLAYER_TARGET_CHANGED")

frame:SetScript("OnEvent", function(_, event)
    if event == "PLAYER_LOGIN" then
        ResolvePlayerName()
        if UnitClass then
            local _, playerClass = UnitClass("player")
            if type(playerClass) == "string" and playerClass ~= "" then
                PilouCoachCharDB.class = playerClass
            end
        end
        if PilouCoachDB.uiShown == nil then
            PilouCoachDB.uiShown = true
        end
        ScanBags()
        BuildMiniUI()
        UpdateMiniUI()
        if PilouCoachDB.uiShown then
            miniUI:Show()
        else
            miniUI:Hide()
        end
    elseif event == "BAG_UPDATE_DELAYED" then
        ScanBags()
    elseif event == "PLAYER_TARGET_CHANGED" then
        CheckDummyTarget()
        UpdateMiniUI()
    end
end)

if TooltipDataProcessor and TooltipDataProcessor.AddTooltipPostCall then
    TooltipDataProcessor.AddTooltipPostCall(Enum.TooltipDataType.Item, function(tooltip, data)
        if not data or not data.id then
            return
        end
        local entry = PilouCoachData.items and PilouCoachData.items[data.id]
        if not entry then
            return
        end
        local meta = PilouCoachData.meta
        if type(meta) == "table" and meta.mode == "simc" and entry.simulated == true and type(entry.deltaPct) == "number" then
            local sign = entry.deltaPct >= 0 and "+" or ""
            local color = entry.deltaPct >= 0 and GREEN_FONT_COLOR or RED_FONT_COLOR
            tooltip:AddLine(
                string.format(L("tooltip_simc"), sign, entry.deltaPct),
                color.r,
                color.g,
                color.b
            )
        else
            local ilvl = type(entry.ilvl) == "number" and entry.ilvl or 0
            local color = GRAY_FONT_COLOR or { r = 0.5, g = 0.5, b = 0.5 }
            tooltip:AddLine(
                string.format(L("tooltip_nosim"), ilvl),
                color.r,
                color.g,
                color.b
            )
        end
    end)
end

SLASH_PILOUCOACH1 = "/pc"
SlashCmdList.PILOUCOACH = function(msg)
    local cmd, rest = msg:match("^(%S*)%s*(.-)$")
    cmd = (cmd or ""):lower()
    if cmd == "strat" and rest ~= "" then
        PilouCoachDB.strat = rest
        print(string.format(L("strat_msg"), PLAYER_NAME, rest))
        UpdateMiniUI()
    elseif cmd == "scan" then
        local count = ScanBags()
        print(string.format(L("scan_reload"), count))
    elseif cmd == "log" then
        if LoggingCombat then
            LoggingCombat(not LoggingCombat())
            UpdateMiniUI()
        end
    elseif cmd == "lang" and rest ~= "" then
        local l = rest:lower()
        if l == "fr" or l == "en" or l == "auto" then
            PilouCoachDB.lang = l
            print(string.format(L("lang_msg"), l))
            UpdateMiniUI()
        else
            print(L("help"))
        end
    elseif cmd == "ui" then
        local ui = BuildMiniUI()
        local shouldShow = not ui:IsShown()
        PilouCoachDB.uiShown = shouldShow
        if shouldShow then
            UpdateMiniUI()
            ui:Show()
        else
            ui:Hide()
        end
    else
        print(L("help"))
    end
end

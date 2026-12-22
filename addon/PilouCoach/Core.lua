PilouCoachDB = PilouCoachDB or { strat = "default", loot = {}, uiShown = true, lang = "auto" }
PilouCoachCharDB = PilouCoachCharDB or { bags = {}, updatedAt = 0 }
PilouCoachData = PilouCoachData or { generatedAt = 0, meta = { mode = "passthrough", generatedAt = "" }, debrief = "", items = {} }

local STRAT_ORDER = { "default", "test", "st", "aoe" }
local PLAYER_NAME = PilouCoachDB.player or ""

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
        auto_log = "|cff8899aa[%s]|r |cff00ff88PilouCoach|r Auto-combatlog active sur poteau.",
        log_on_msg = "|cff8899aa[%s]|r |cff00ff88PilouCoach|r Combatlog |cff00ff88ON|r.",
        log_off_msg = "|cff8899aa[%s]|r |cff00ff88PilouCoach|r Combatlog |cffcc5555OFF|r.",
        log_info_on = "Log: |cff00ff88ON|r %s",
        log_info_off = "Log: |cffcc5555OFF|r",
        log_info_off_at = "Log: |cffcc5555OFF|r (%s)",
        dummy_start_msg = "|cff8899aa[%s]|r |cff00ff88PilouCoach|r Combat poteau demarre (%s).",
        dummy_end_msg = "|cff8899aa[%s]|r |cff00ff88PilouCoach|r Combat poteau termine (%s).",
        dummy_timer_live = "|cff00ff88Poteau %s|r",
        dummy_timer_last = "Poteau: %s",
        dummy_timer_none = "Poteau: —",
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
        auto_log = "|cff8899aa[%s]|r |cff00ff88PilouCoach|r Auto-combatlog enabled on dummy.",
        log_on_msg = "|cff8899aa[%s]|r |cff00ff88PilouCoach|r Combatlog |cff00ff88ON|r.",
        log_off_msg = "|cff8899aa[%s]|r |cff00ff88PilouCoach|r Combatlog |cffcc5555OFF|r.",
        log_info_on = "Log: |cff00ff88ON|r %s",
        log_info_off = "Log: |cffcc5555OFF|r",
        log_info_off_at = "Log: |cffcc5555OFF|r (%s)",
        dummy_start_msg = "|cff8899aa[%s]|r |cff00ff88PilouCoach|r Dummy combat started (%s).",
        dummy_end_msg = "|cff8899aa[%s]|r |cff00ff88PilouCoach|r Dummy combat ended (%s).",
        dummy_timer_live = "|cff00ff88Dummy %s|r",
        dummy_timer_last = "Dummy: %s",
        dummy_timer_none = "Dummy: —",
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

local function ComputeShortHash(input)
    if type(input) ~= "string" or input == "" then
        return ""
    end
    -- Deterministic 32-bit FNV-1a hash (pure Lua 5.1 safe, no bit library required)
    local h = 2166136261
    for i = 1, #input do
        local b = string.byte(input, i)
        -- XOR approximation is unnecessary; use rolling prime multiply mod 2^32
        h = (h * 16777619 + b) % 4294967296
    end
    return string.format("%08x", h)
end

local function ResolveActiveSpecID()
    if GetSpecialization and GetSpecializationInfo then
        local specIndex = GetSpecialization()
        if specIndex then
            local specID = GetSpecializationInfo(specIndex)
            if type(specID) == "number" and specID > 0 then
                return specID
            end
        end
    end
    return nil
end

local function CollectTalentSpellIDs(configID)
    local seen = {}
    local ids = {}
    if not (C_Traits and C_Traits.GetConfigInfo and C_Traits.GetTreeNodes and C_Traits.GetNodeInfo and C_Traits.GetEntryInfo and C_Traits.GetDefinitionInfo) then
        return ids
    end
    local configInfo = C_Traits.GetConfigInfo(configID)
    if not configInfo or type(configInfo.treeIDs) ~= "table" then
        return ids
    end
    for _, treeID in ipairs(configInfo.treeIDs) do
        local nodes = C_Traits.GetTreeNodes(treeID)
        if type(nodes) == "table" then
            for _, nodeID in ipairs(nodes) do
                local nodeInfo = C_Traits.GetNodeInfo(configID, nodeID)
                if nodeInfo and type(nodeInfo.activeRank) == "number" and nodeInfo.activeRank > 0 then
                    local entryID = nodeInfo.activeEntry and nodeInfo.activeEntry.entryID
                    if entryID then
                        local entryInfo = C_Traits.GetEntryInfo(configID, entryID)
                        if entryInfo and entryInfo.definitionID then
                            local defInfo = C_Traits.GetDefinitionInfo(entryInfo.definitionID)
                            local spellID = defInfo and (defInfo.spellID or defInfo.overriddenSpellID)
                            if type(spellID) == "number" and spellID > 0 and not seen[spellID] then
                                seen[spellID] = true
                                table.insert(ids, spellID)
                            end
                        end
                    end
                end
            end
        end
    end
    table.sort(ids)
    return ids
end

local function SyncTalentLoadout()
    local specID = ResolveActiveSpecID()
    if specID then
        PilouCoachCharDB.spec_id = specID
    end

    local talentString = ""
    local spellIDs = {}
    if C_ClassTalents and C_ClassTalents.GetActiveConfigID and C_Traits then
        local configID = C_ClassTalents.GetActiveConfigID()
        if configID then
            if C_Traits.GenerateImportString then
                local ok, generated = pcall(C_Traits.GenerateImportString, configID)
                if ok and type(generated) == "string" then
                    talentString = generated
                end
            end
            local okIds, collected = pcall(CollectTalentSpellIDs, configID)
            if okIds and type(collected) == "table" then
                spellIDs = collected
            end
        end
    end

    PilouCoachCharDB.talent_string = talentString
    PilouCoachCharDB.talent_spell_ids = spellIDs

    local hashSeed = tostring(PilouCoachCharDB.spec_id or 0) .. ":" .. talentString
    if talentString == "" and #spellIDs > 0 then
        local parts = {}
        for _, sid in ipairs(spellIDs) do
            table.insert(parts, tostring(sid))
        end
        hashSeed = tostring(PilouCoachCharDB.spec_id or 0) .. ":" .. table.concat(parts, ",")
    end
    PilouCoachCharDB.build_hash = (talentString ~= "" or #spellIDs > 0) and ComputeShortHash(hashSeed) or ""
    PilouCoachCharDB.updatedAt = time()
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

local function FormatClock(epoch)
    if type(date) == "function" then
        if epoch then
            return date("%H:%M:%S", epoch)
        end
        return date("%H:%M:%S")
    end
    return "--:--:--"
end

local function FormatDuration(seconds)
    if type(seconds) ~= "number" or seconds < 0 then
        seconds = 0
    end
    local mins = math.floor(seconds / 60)
    local secs = seconds - (mins * 60)
    return string.format("%02d:%04.1f", mins, secs)
end

local logState = {
    active = false,
    startedClock = "",
    startedEpoch = 0,
    stoppedClock = "",
    stoppedEpoch = 0,
}

local dummyCombat = {
    active = false,
    startTime = 0,
    startEpoch = 0,
    startClock = "",
    target = "",
    lastDuration = nil,
    lastStartClock = "",
    lastEndClock = "",
}

local function SyncLogState(announce, forcedState)
    if not LoggingCombat then
        return false
    end
    local raw = forcedState
    if raw == nil then
        raw = LoggingCombat()
    end
    -- LoggingCombat() peut retourner nil pendant une transition ou un rate-limit :
    -- ne pas l'interpreter comme false pour eviter le bagottement ON/OFF.
    if raw == nil then
        return false
    end
    local current = raw and true or false
    if current == logState.active then
        return false
    end
    local nowClock = FormatClock()
    local nowEpoch = time()
    logState.active = current
    if current then
        logState.startedClock = nowClock
        logState.startedEpoch = nowEpoch
        PilouCoachCharDB.lastLogEvent = {
            state = "on",
            clock = nowClock,
            epoch = nowEpoch,
        }
        if announce then
            print(string.format(L("log_on_msg"), nowClock))
        end
    else
        logState.stoppedClock = nowClock
        logState.stoppedEpoch = nowEpoch
        PilouCoachCharDB.lastLogEvent = {
            state = "off",
            clock = nowClock,
            epoch = nowEpoch,
        }
        if announce then
            print(string.format(L("log_off_msg"), nowClock))
        end
    end
    return true
end

local function SetLoggingCombat(enabled, announce)
    if not LoggingCombat then
        return
    end
    local result = LoggingCombat(enabled)
    if result ~= nil then
        SyncLogState(announce, result)
    end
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
    ui:SetSize(268, 136)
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
        local current = LoggingCombat()
        local active = (current ~= nil) and current or logState.active
        SetLoggingCombat(not active, true)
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

    -- Row 3: Log timestamp + Dummy combat timer
    local logInfoText = ui:CreateFontString(nil, "OVERLAY")
    logInfoText:SetFont(STANDARD_TEXT_FONT, 9, "")
    logInfoText:SetPoint("TOPLEFT", 8, -82)
    logInfoText:SetJustifyH("LEFT")
    logInfoText:SetWordWrap(false)
    logInfoText:SetTextColor(0.76, 0.81, 0.88, 1)
    logInfoText:SetText(L("log_info_off"))
    ui.logInfoText = logInfoText

    local timerText = ui:CreateFontString(nil, "OVERLAY")
    timerText:SetFont(STANDARD_TEXT_FONT, 9, "")
    timerText:SetPoint("TOPRIGHT", -8, -82)
    timerText:SetJustifyH("RIGHT")
    timerText:SetWordWrap(false)
    timerText:SetTextColor(0.68, 0.74, 0.82, 1)
    timerText:SetText(L("dummy_timer_none"))
    ui.timerText = timerText

    -- Row 4: Last pull summary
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

local function UpdateLogAndTimerTexts()
    if not miniUI then
        return
    end
    if miniUI.logInfoText then
        if logState.active then
            local clock = logState.startedClock ~= "" and logState.startedClock or FormatClock()
            miniUI.logInfoText:SetText(string.format(L("log_info_on"), clock))
        elseif logState.stoppedClock ~= "" then
            miniUI.logInfoText:SetText(string.format(L("log_info_off_at"), logState.stoppedClock))
        else
            miniUI.logInfoText:SetText(L("log_info_off"))
        end
    end
    if miniUI.timerText then
        if dummyCombat.active then
            local elapsed = math.max(0, GetTime() - dummyCombat.startTime)
            miniUI.timerText:SetText(string.format(L("dummy_timer_live"), FormatDuration(elapsed)))
        elseif type(dummyCombat.lastDuration) == "number" then
            miniUI.timerText:SetText(string.format(L("dummy_timer_last"), FormatDuration(dummyCombat.lastDuration)))
        else
            miniUI.timerText:SetText(L("dummy_timer_none"))
        end
    end
end

UpdateMiniUI = function()
    if not miniUI then
        return
    end
    SyncLogState(false)
    local isLogging = logState.active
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
    UpdateLogAndTimerTexts()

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

local function IsTargetDummy()
    if not UnitExists("target") or UnitIsPlayer("target") then
        return false, nil
    end
    local ok, isDummy, rawName = pcall(function()
        local name = UnitName("target") or ""
        local lower = name:lower()
        local matched = lower:find("dummy") or lower:find("mannequin") or lower:find("training")
        return matched ~= nil, name
    end)
    if ok and isDummy then
        return true, rawName
    end
    return false, nil
end

local function CheckDummyTarget()
    local isDummy = IsTargetDummy()
    if isDummy and LoggingCombat then
        local current = LoggingCombat()
        if current == false or (current == nil and not logState.active) then
            SetLoggingCombat(true, false)
            print(string.format(L("auto_log"), logState.startedClock ~= "" and logState.startedClock or FormatClock()))
        end
    end
end

local function StartDummyTimer(targetName)
    if dummyCombat.active then
        return
    end
    local nowClock = FormatClock()
    local nowEpoch = time()
    dummyCombat.active = true
    dummyCombat.startTime = GetTime()
    dummyCombat.startEpoch = nowEpoch
    dummyCombat.startClock = nowClock
    dummyCombat.target = targetName or ""

    if LoggingCombat then
        local current = LoggingCombat()
        if current == false or (current == nil and not logState.active) then
            SetLoggingCombat(true, false)
            print(string.format(L("auto_log"), logState.startedClock ~= "" and logState.startedClock or nowClock))
        end
    end
    print(string.format(L("dummy_start_msg"), nowClock, dummyCombat.target ~= "" and dummyCombat.target or "?"))
    UpdateMiniUI()
end

local function StopDummyTimer()
    if not dummyCombat.active then
        return
    end
    local elapsed = math.max(0, GetTime() - dummyCombat.startTime)
    local endClock = FormatClock()
    local endEpoch = time()
    dummyCombat.active = false
    dummyCombat.lastDuration = elapsed
    dummyCombat.lastStartClock = dummyCombat.startClock
    dummyCombat.lastEndClock = endClock

    PilouCoachCharDB.lastDummyCombat = {
        target = dummyCombat.target,
        startClock = dummyCombat.startClock,
        startEpoch = dummyCombat.startEpoch,
        endClock = endClock,
        endEpoch = endEpoch,
        duration = math.floor(elapsed * 10 + 0.5) / 10,
        logActive = LoggingCombat and LoggingCombat() or false,
    }
    print(string.format(L("dummy_end_msg"), endClock, FormatDuration(elapsed)))
    UpdateMiniUI()
end

local frame = CreateFrame("Frame")
frame:RegisterEvent("PLAYER_LOGIN")
frame:RegisterEvent("BAG_UPDATE_DELAYED")
frame:RegisterEvent("PLAYER_TARGET_CHANGED")
frame:RegisterEvent("PLAYER_REGEN_DISABLED")
frame:RegisterEvent("PLAYER_REGEN_ENABLED")
frame:RegisterEvent("TRAIT_CONFIG_UPDATED")
frame:RegisterEvent("PLAYER_SPECIALIZATION_CHANGED")

local timerAccum = 0
local logPollAccum = 0
frame:SetScript("OnUpdate", function(_, elapsed)
    if dummyCombat.active then
        timerAccum = timerAccum + elapsed
        if timerAccum >= 0.1 then
            timerAccum = 0
            UpdateLogAndTimerTexts()
        end
    else
        timerAccum = 0
    end

    logPollAccum = logPollAccum + elapsed
    if logPollAccum >= 1.0 then
        logPollAccum = 0
        if SyncLogState(false) then
            UpdateMiniUI()
        end
    end
end)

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
        SyncLogState(false)
        SyncTalentLoadout()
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
        if UnitAffectingCombat and UnitAffectingCombat("player") and not dummyCombat.active then
            local isDummy, targetName = IsTargetDummy()
            if isDummy then
                StartDummyTimer(targetName)
                return
            end
        end
        UpdateMiniUI()
    elseif event == "PLAYER_REGEN_DISABLED" then
        local isDummy, targetName = IsTargetDummy()
        if isDummy then
            StartDummyTimer(targetName)
        end
    elseif event == "PLAYER_REGEN_ENABLED" then
        StopDummyTimer()
    elseif event == "TRAIT_CONFIG_UPDATED" or event == "PLAYER_SPECIALIZATION_CHANGED" then
        SyncTalentLoadout()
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
            local current = LoggingCombat()
            local active = (current ~= nil) and current or logState.active
            SetLoggingCombat(not active, true)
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

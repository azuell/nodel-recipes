' Nodel playback / volume / mute control plugin for BA:connected shows
' Registered as script plugin "Nodel" (the player calls Nodel_Initialize at show start).
' Rewrite of the azuell/nodel-recipes Brightscript plugin: no SSH/password changes,
' no forced power-save, per-zone media awareness, state read back from the show.
'
' HTTP (port 8081), every endpoint returns the status JSON:
'   /status
'   /playback?state=play|pause[&zone=<zone name>]
'   /volume?level=0-100
'   /mute?state=true|false
'   /state?name=<state name>[&zone=<zone name>]   jump straight to a media state (no UDP/BA event needed)
'   /refresh[?zone=<zone name>]   reload the web page of a zone that is showing HTML
'   /seek?position=<milliseconds>[&zone=<zone name>]   scrub the video that is playing (status gives position and duration)

function Nodel_Initialize(msgPort as object, userVariables as object, bsp as object) as object
	n = {}
	n.msgPort = msgPort
	n.bsp = bsp
	n.volume = 100
	n.muted = false
	n.paused = {}
	n.lastState = {}
	n.ProcessEvent = Nodel_ProcessEvent

	n.server = CreateObject("roHttpServer", { port: 8081 })
	n.server.SetPort(msgPort)
	n.handlers = {
		status:   { HandleEvent: Nodel_HandleStatus, mVar: n },
		playback: { HandleEvent: Nodel_HandlePlayback, mVar: n },
		volume:   { HandleEvent: Nodel_HandleVolume, mVar: n },
		mute:     { HandleEvent: Nodel_HandleMute, mVar: n },
		state:    { HandleEvent: Nodel_HandleState, mVar: n },
		refresh:  { HandleEvent: Nodel_HandleRefresh, mVar: n },
		seek:     { HandleEvent: Nodel_HandleSeek, mVar: n }
	}
	n.server.AddGetFromEvent({ url_path: "/status", user_data: n.handlers.status })
	n.server.AddGetFromEvent({ url_path: "/playback", user_data: n.handlers.playback })
	n.server.AddGetFromEvent({ url_path: "/volume", user_data: n.handlers.volume })
	n.server.AddGetFromEvent({ url_path: "/mute", user_data: n.handlers.mute })
	n.server.AddGetFromEvent({ url_path: "/state", user_data: n.handlers.state })
	n.server.AddGetFromEvent({ url_path: "/refresh", user_data: n.handlers.refresh })
	n.server.AddGetFromEvent({ url_path: "/seek", user_data: n.handlers.seek })

	return n
end function

function Nodel_ProcessEvent(event as object) as boolean
	if type(event) = "roHttpEvent" then
		userData = event.GetUserData()
		if type(userData) = "roAssociativeArray" and type(userData.HandleEvent) = "roFunction" then
			userData.HandleEvent(userData, event)
			return true
		end if
	end if
	Nodel_KeepPaused(m)
	return false
end function

function Nodel_Str(value as dynamic) as string
	t = type(value)
	if t = "roString" or t = "String" then return value
	return ""
end function

function Nodel_ActiveState(zone as object) as object
	if type(zone) = "roAssociativeArray" and type(zone.activeState) = "roAssociativeArray" then return zone.activeState
	return invalid
end function

' image, video, audio, liveVideo, mediaList, html5... (what the zone is playing right now)
function Nodel_Media(zone as object) as string
	state = Nodel_ActiveState(zone)
	if state = invalid then return ""
	return Nodel_Str(state.type$)
end function

function Nodel_StateName(zone as object) as string
	state = Nodel_ActiveState(zone)
	if state = invalid then return ""
	return Nodel_Str(state.name$)
end function

function Nodel_Players(zone as object) as object
	players = []
	if type(zone.videoPlayer) = "roVideoPlayer" then players.push(zone.videoPlayer)
	if type(zone.audioPlayer) = "roAudioPlayer" then players.push(zone.audioPlayer)
	return players
end function

sub Nodel_ApplyVolume(n as object)
	level = n.volume
	if n.muted then level = 0

	for each zone in n.bsp.sign.zonesHSM
		if type(zone) = "roAssociativeArray" then
			if type(zone.videoPlayer) = "roVideoPlayer" then
				zone.videoPlayer.SetVolume(level)
				if type(zone.videoChannelVolumes) = "roArray" then
					for i% = 0 to 5
						zone.videoChannelVolumes[i%] = level
					next
				end if
			end if
			if type(zone.audioPlayer) = "roAudioPlayer" then
				zone.audioPlayer.SetVolume(level)
				if type(zone.audioChannelVolumes) = "roArray" then
					for i% = 0 to 5
						zone.audioChannelVolumes[i%] = level
					next
				end if
			end if
		end if
	next
end sub

sub Nodel_PauseZone(zone as object)
	for each player in Nodel_Players(zone)
		player.Pause()
	next
end sub

' A pause stays in force when the content changes (from Nodel or from the show itself): whenever a zone is on
' a new state and the user has paused it, the new video/audio is paused too.
sub Nodel_KeepPaused(n as object)
	for each zone in n.bsp.sign.zonesHSM
		if type(zone) = "roAssociativeArray" then
			key = Nodel_Str(zone.name$)
			state = Nodel_StateName(zone)
			changed = true
			if n.lastState.DoesExist(key) then changed = (n.lastState[key] <> state)
			if changed then
				n.lastState[key] = state
				media = Nodel_Media(zone)
				if n.paused.DoesExist(key) and (media = "video" or media = "audio") then Nodel_PauseZone(zone)
			end if
		end if
	next
end sub

sub Nodel_SetPlayback(n as object, play as boolean, zoneName as string)
	for each zone in n.bsp.sign.zonesHSM
		if type(zone) = "roAssociativeArray" then
			media = Nodel_Media(zone)
			' stills have nothing to pause
			if (media = "video" or media = "audio") and (zoneName = "" or lcase(Nodel_Str(zone.name$)) = lcase(zoneName)) then
				key = Nodel_Str(zone.name$)
				for each player in Nodel_Players(zone)
					if play then
						player.Resume()
					else
						player.Pause()
					end if
				next
				if play then
					n.paused.Delete(key)
				else
					n.paused[key] = true
				end if
			end if
		end if
	next
end sub

' Wrapper put on the active state for one event: answers NODEL_GOTO with a normal HSM transition to the target
' (so the show exits/enters states exactly as it would for a BA transition), everything else goes to the real handler.
function Nodel_GotoHandler(event as object, stateData as object) as string
	if type(event) = "roAssociativeArray" then
		if event["EventType"] = "NODEL_GOTO" then
			stateData.nextState = m.nodelTarget
			return "TRANSITION"
		end if
	end if
	return m.nodelOrig(event, stateData)
end function

function Nodel_Goto(n as object, zone as object, name as string) as boolean
	if type(zone.stateTable) <> "roAssociativeArray" then return false
	if not zone.stateTable.DoesExist(name) then return false

	target = zone.stateTable[name]
	cur = Nodel_ActiveState(zone)
	if type(target) <> "roAssociativeArray" or cur = invalid then return false
	if Nodel_Str(target.type$) = "superState" then return false

	orig = cur.HStateEventHandler
	cur.nodelOrig = orig
	cur.nodelTarget = target
	cur.HStateEventHandler = Nodel_GotoHandler
	zone.Dispatch({ EventType: "NODEL_GOTO" })
	cur.HStateEventHandler = orig
	cur.Delete("nodelOrig")
	cur.Delete("nodelTarget")
	Nodel_KeepPaused(n)
	return true
end function

' states a zone can be sent to (everything except super states)
function Nodel_StateList(zone as object) as object
	list = []
	if type(zone.stateTable) = "roAssociativeArray" then
		for each key in zone.stateTable
			st = zone.stateTable[key]
			if type(st) = "roAssociativeArray" then
				t = Nodel_Str(st.type$)
				if t <> "superState" then list.push({ name: key, type: t })
			end if
		next
	end if
	return list
end function

' position and length (milliseconds) of the video in a zone, or invalid. Eval keeps a firmware without these getters from crashing the script.
function Nodel_Position(zone as object) as object
	if type(zone.videoPlayer) <> "roVideoPlayer" then return invalid
	p = zone.videoPlayer
	played = invalid
	total = invalid
	if Eval("played = p.GetPlaybackPosition()") <> &hFC or Eval("total = p.GetDuration()") <> &hFC then return invalid
	if played = invalid or total = invalid then return invalid
	return { position: played, duration: total }
end function

sub Nodel_SendStatus(n as object, e as object)
	zones = []
	for each zone in n.bsp.sign.zonesHSM
		if type(zone) = "roAssociativeArray" then
			name = Nodel_Str(zone.name$)
			state = Nodel_StateName(zone)
			paused = n.paused.DoesExist(name)
			entry = { name: name, type: Nodel_Str(zone.type$), state: state, media: Nodel_Media(zone), paused: paused, states: Nodel_StateList(zone) }
			if Nodel_Media(zone) = "video" then
				pd = Nodel_Position(zone)
				if pd <> invalid then
					entry.position = pd.position
					entry.duration = pd.duration
				end if
			end if
			zones.push(entry)
		end if
	next

	out = { volume: n.volume, muted: n.muted, zones: zones }
	if type(n.bsp.activePresentation$) = "roString" or type(n.bsp.activePresentation$) = "String" then out.presentation = n.bsp.activePresentation$

	e.AddResponseHeader("Content-type", "application/json")
	e.SetResponseBodyString(FormatJson(out))
	e.SendResponse(200)
end sub

function Nodel_HandleStatus(userData as object, e as object) as boolean
	Nodel_SendStatus(userData.mVar, e)
	return true
end function

function Nodel_HandlePlayback(userData as object, e as object) as boolean
	n = userData.mVar
	args = e.GetRequestParams()
	zoneName = ""
	if args.zone <> invalid then zoneName = args.zone
	if args.state <> invalid then
		if lcase(args.state) = "play" then Nodel_SetPlayback(n, true, zoneName)
		if lcase(args.state) = "pause" then Nodel_SetPlayback(n, false, zoneName)
	end if
	Nodel_SendStatus(n, e)
	return true
end function

function Nodel_HandleVolume(userData as object, e as object) as boolean
	n = userData.mVar
	args = e.GetRequestParams()
	if args.level <> invalid then
		level = Int(Val(args.level))
		if level < 0 then level = 0
		if level > 100 then level = 100
		n.volume = level
		Nodel_ApplyVolume(n)
	end if
	Nodel_SendStatus(n, e)
	return true
end function

function Nodel_HandleMute(userData as object, e as object) as boolean
	n = userData.mVar
	args = e.GetRequestParams()
	if args.state <> invalid then
		n.muted = (lcase(args.state) = "true")
		Nodel_ApplyVolume(n)
	end if
	Nodel_SendStatus(n, e)
	return true
end function

function Nodel_HandleState(userData as object, e as object) as boolean
	n = userData.mVar
	args = e.GetRequestParams()
	if args.name <> invalid then
		zoneName = ""
		if args.zone <> invalid then zoneName = args.zone
		for each zone in n.bsp.sign.zonesHSM
			if type(zone) = "roAssociativeArray" then
				if zoneName = "" or lcase(Nodel_Str(zone.name$)) = lcase(zoneName) then
					' first zone that has the state; choosing the state already showing does nothing (that is /refresh)
					if lcase(Nodel_StateName(zone)) <> lcase(args.name) then
						if Nodel_Goto(n, zone, args.name) then exit for
					end if
				end if
			end if
		next
	end if
	Nodel_SendStatus(n, e)
	return true
end function

' Re-enter the current state of any zone showing HTML: the show leaves and enters it again, which loads the page afresh
function Nodel_HandleRefresh(userData as object, e as object) as boolean
	n = userData.mVar
	args = e.GetRequestParams()
	zoneName = ""
	if args.zone <> invalid then zoneName = args.zone
	for each zone in n.bsp.sign.zonesHSM
		if type(zone) = "roAssociativeArray" then
			if Nodel_Media(zone) = "html5" and (zoneName = "" or lcase(Nodel_Str(zone.name$)) = lcase(zoneName)) then
				Nodel_Goto(n, zone, Nodel_StateName(zone))
			end if
		end if
	next
	Nodel_SendStatus(n, e)
	return true
end function


function Nodel_HandleSeek(userData as object, e as object) as boolean
	n = userData.mVar
	args = e.GetRequestParams()
	if args.position <> invalid then
		ms = Int(Val(args.position))
		if ms < 0 then ms = 0
		zoneName = ""
		if args.zone <> invalid then zoneName = args.zone
		for each zone in n.bsp.sign.zonesHSM
			if type(zone) = "roAssociativeArray" then
				if Nodel_Media(zone) = "video" and (zoneName = "" or lcase(Nodel_Str(zone.name$)) = lcase(zoneName)) then
					p = zone.videoPlayer
					Eval("p.Seek(ms)")
					exit for
				end if
			end if
		next
	end if
	Nodel_SendStatus(n, e)
	return true
end function

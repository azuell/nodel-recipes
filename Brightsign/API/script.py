'''
NOT VERIFIED. IN PRODUCTION

*BrightSign* using its built-in API (HTTP Digest authentication)

---

`REV 6 2026.12.10 azuell`

* Control with reboot, screen on/off
* Upload files/folders from the node folder to the player, download files from the player
* Automatic plugin upload for: Playback, volume, mute, content (state) selection and a progress bar to scrub video 
* Optional authentication using HTTP Digest authentication
* Optional remote IP binding
* Snapshots on demand

**REVISION HISTORY**

* rev 6: Add file listing, upload (file or folder), download (file or whole folder), playback/volume/mute via a plugin the node installs itself (plugin/Nodel.brs)
* rev 5: Expand to handle PUT request, Add ScreenPower (screen power save mode), video mode, reboot
* rev 4: Add authentication, remote IP binding, cleanup logging/status
* rev 3: BrightSign monitoring only using its built-in API (no authentication)

**TO DO**

* multi-output players - currently all outputs hardcoded to 0

'''

import hashlib, os, socket, urllib2
from java.lang import Throwable

socket.setdefaulttimeout(10) # urllib2 has no timeout argument in Jython 2.5

STATUS_CHECK_INTERVAL = 60 # seconds

_authenticationRequired = False
_username = None
_password = None

_lastReceive = 0

param_login = Parameter({'title': 'Brightsign Login', 'schema': {'type': 'object', 'properties': {
  'required': {'title': 'Require Authentication?', 'type': 'boolean', 'order': 1},
  'username': {'title': 'Username', 'type': 'string',  'hint': 'admin', 'order': 2},
  'password': {'title': 'Password', 'type': 'string',  'hint': 'password', 'order': 3}}}})

param_IPAddress = Parameter({'title': 'IP Address', 'schema': {'type': 'string', 'hint': '(overrides bindings)'}})

param_autoInstall = Parameter({'title': 'Install Plugin Automatically', 'schema': {'type': 'boolean', 'hint': 'Installs the Nodel plugin and reboots the player when the plugin is not found (e.g. after a BA:connected publish)'}})

local_event_IPAddress = LocalEvent({'group': 'Addressing', 'schema': {'type': 'string'}})

def remote_event_IPAddress(arg):
  if is_blank(param_IPAddress) and arg != local_event_IPAddress.getArg():
    info(0, 'IP address updated to %s from binding (previously %s)' % (arg, local_event_IPAddress.getArg()))
    local_event_IPAddress.emit(arg)

local_event_Name        = LocalEvent({'group': 'Information', 'order': 1, 'schema': {'type': 'string'}})
local_event_Desc        = LocalEvent({'group': 'Information', 'order': 2, 'schema': {'type': 'string'}})
local_event_Uptime      = LocalEvent({'group': 'Information', 'order': 3, 'schema': {'type': 'string'}})

local_event_Serial      = LocalEvent({'group': 'Information', 'order': 4, 'schema': {'type': 'string'}})
local_event_Model       = LocalEvent({'group': 'Information', 'order': 5, 'schema': {'type': 'string'}})
local_event_FW          = LocalEvent({'group': 'Information', 'order': 6, 'schema': {'type': 'string'}})
local_event_BootVersion = LocalEvent({'group': 'Information', 'order': 7, 'schema': {'type': 'string'}})

local_event_VideoMode   = LocalEvent({'group': 'Information', 'order': 8, 'schema': {'type': 'string'}})

local_event_Snapshot    = LocalEvent({'group': 'Information', 'order': 9, 'schema': {'type': 'string'}})

local_event_ScreenPower = LocalEvent({'group': 'Control', 'schema': {'type': 'string', 'enum': ['On', 'Off']}})

# Playback controls need the Nodel plugin on the player (see InstallPlugin)
local_event_Volume   = LocalEvent({'group': 'Playback', 'order': 1, 'schema': {'type': 'integer'}})
local_event_Mute     = LocalEvent({'group': 'Playback', 'order': 2, 'schema': {'type': 'string', 'enum': ['On', 'Off']}})
local_event_Playback = LocalEvent({'group': 'Playback', 'order': 3, 'desc': 'On = playing, Off = paused', 'schema': {'type': 'string', 'enum': ['On', 'Off']}})
local_event_State    = LocalEvent({'group': 'Playback', 'order': 5, 'desc': 'Media state (content) the show is on now', 'schema': {'type': 'string'}})
local_event_States   = LocalEvent({'group': 'Playback', 'order': 6, 'desc': 'Media states the show can be sent to (feeds the dashboard dropdown)', 'schema': {'type': 'array', 'items': {'type': 'object', 'properties': {
  'key':   {'type': 'string', 'order': 1},
  'value': {'type': 'string', 'order': 2}}}}})
local_event_Progress  = LocalEvent({'group': 'Playback', 'order': 7, 'desc': 'How far through the video, in percent', 'schema': {'type': 'integer'}})
local_event_Elapsed   = LocalEvent({'group': 'Playback', 'order': 8, 'desc': 'Time played, m:ss', 'schema': {'type': 'string'}})
local_event_Remaining = LocalEvent({'group': 'Playback', 'order': 9, 'desc': 'Time left, -m:ss', 'schema': {'type': 'string'}})
local_event_Media    = LocalEvent({'group': 'Playback', 'order': 4, 'desc': 'What the show is playing now: image, video, audio... (none = plugin not reachable)', 'schema': {'type': 'string'}})

def main():
  # IP address: parameter overrides bindings, otherwise the last bound address is used
  if not is_blank(param_IPAddress):
    previous = local_event_IPAddress.getArg()
    if param_IPAddress != previous:
      info(0, 'IP address set to %s from parameter (previously %s)' % (param_IPAddress, previous))
  local_event_IPAddress.emit(param_IPAddress)

  # Set login information for authentication if required
  global _authenticationRequired
  global _username, _password
  if param_login and param_login.get('required'):
    _authenticationRequired = True
    _username = param_login.get('username')
    _password = param_login.get('password')

    if is_blank(_username):
      error(0, 'Authentication is required but no username was provided')
    if is_blank(_password):
      error(0, 'Authentication is required but no password was provided')
  else:
    _authenticationRequired = False
    warn(0, 'Authentication marked as not required. Please add log in information if access issues arise')

### HTTP Communications (with Digest authentication)

def requestAPI(path, method='GET', body=None, contentType='application/json'):
  ipAddress = local_event_IPAddress.getArg()
  if is_blank(ipAddress):
    warn(0, 'No IP address (provide one, or bind the IP Address remote event)')
    return

  if _authenticationRequired and (is_blank(_username) or is_blank(_password)):
    warn(0, 'Request not sent: authentication is required but username or password is missing')
    return

  url = 'http://%s%s' % (ipAddress, path)

  try:
    if not _authenticationRequired:
      return get_url(url, method=method, post=body, contentType=contentType if body else None)

    # get_url can not answer a Digest challenge, but urllib2 can
    passwords = urllib2.HTTPPasswordMgrWithDefaultRealm()
    passwords.add_password(None, url, _username, _password)

    data = (body or '') if method != 'GET' else None
    headers = {'Content-Type': contentType} if body else {}
    request = urllib2.Request(url, data, headers)
    request.get_method = lambda: method # allow PUT DELETE etc beyond GET/POST
    return readAndClose(lambda: urllib2.build_opener(ClosingDigestAuthHandler(passwords)).open(request))

  except (Exception, Throwable), e: # get_url raises Java exceptions
    warn(0, 'Request failed: %s' % e)

class ClosingDigestAuthHandler(urllib2.HTTPDigestAuthHandler):
  # urllib2 never closes the first (401) response of a Digest handshake, which leaks a socket on every request
  def http_error_401(self, req, fp, code, msg, headers):
    try:
      return urllib2.HTTPDigestAuthHandler.http_error_401(self, req, fp, code, msg, headers)
    finally:
      try:
        fp.close()
      except:
        pass

def readAndClose(opener):
  # Jython does not close a response's socket when it is garbage collected, so every un-closed response leaks a
  # socket (stuck in CLOSE_WAIT) until the host runs out of handles. HTTP errors hold a socket too, so close those.
  resp = None
  try:
    resp = opener()
    return resp.read()
  except urllib2.HTTPError, e:
    try:
      e.close()
    except:
      pass
    raise
  finally:
    if resp is not None:
      try:
        resp.close()
      except:
        pass

### Information and Snapshots

@local_action({'title': 'Get All', 'group': 'Information'})
def Information():
  resp = requestAPI('/api/v1/info', method='GET')
  if resp == None:
    return

  result = json_decode(resp)['data']['result']

  local_event_Uptime.emit(result['upTime'])
  local_event_Name.emit(result['networking']['result']['name'])
  local_event_Desc.emit(result['networking']['result']['description'])

  local_event_Serial.emit(result['serial'])
  local_event_Model.emit(result['model'])
  local_event_FW.emit(result['FWVersion'])
  local_event_BootVersion.emit(result['bootVersion'])

  GetVideoMode.call()
  GetScreenPower.call()
  GetPlayback.call()

@local_action({'title': 'Get Video Mode', 'group': 'Information'})
def GetVideoMode():
  resp = requestAPI('/api/v1/video-mode/', method='GET')
  if resp == None:
    return

  result = json_decode(resp)['data']['result']

  local_event_VideoMode.emit(result['name'])

@local_action({'title': 'Generate Snapshot', 'group': 'Information'})
def Snapshot():
  resp = requestAPI('/api/v1/snapshot', method='POST')
  if resp == None:
    return

  result = json_decode(resp)['data']['result']
  local_event_Snapshot.emit(result['remoteSnapshotThumbnail'])

### Control

@local_action({'title': 'Reboot', 'group': 'Control'})
def Reboot():
  resp = requestAPI('/api/v1/control/reboot', method='PUT')
  if resp == None:
    return

  info(0, 'Reboot: %s' % json_decode(resp)['data']['result']['message'])

@local_action({'title': 'Screen Power', 'group': 'Control', 'schema': {'type': 'string', 'enum': ['On', 'Off']}})
def ScreenPower(arg):
  # Brightsign closest power approximation: screen on = powersave disabled, screen off = powersave enabled
  resp = requestAPI('/api/v1/video/hdmi/output/0/power-save/', method='PUT', body=json_encode({'enabled': arg == 'Off'}))
  if resp == None:
    return

  GetScreenPower.call()

def remote_event_ScreenPower(arg):
  # Allows another node's On/Off event to drive the screen
  if arg in ('On', 'Off') and arg != local_event_ScreenPower.getArg():
    info(0, 'Screen power requested by binding: %s' % arg)
    ScreenPower.call(arg)

@local_action({'title': 'Get Screen Power', 'group': 'Control'})
def GetScreenPower():
  resp = requestAPI('/api/v1/video/hdmi/output/0/power-save/', method='GET')
  if resp == None:
    return

  # screen off = powersave enabled
  local_event_ScreenPower.emit('Off' if json_decode(resp)['data']['result']['enabled'] else 'On')

### Files (storage)

# Player paths start at the storage root, e.g. 'sd/content/video.mp4' (folders need a trailing slash in URLs, files must not)
local_event_Files = LocalEvent({'group': 'Files', 'order': 1, 'schema': {'type': 'array', 'items': {'type': 'object', 'properties': {
  'name': {'type': 'string', 'order': 1},
  'type': {'type': 'string', 'order': 2},
  'size': {'type': 'integer', 'order': 3}}}}})

def cleanPath(path):
  return (path or '').replace('\\', '/').strip('/')

def nodeFolderPath(relative):
  # Resolve a path inside this node's folder (never outside it)
  parts = [p for p in cleanPath(relative).split('/') if p]
  if '..' in parts:
    return None
  return os.path.join(_node.getRoot().getAbsolutePath(), *parts)

def createFolder(folder):
  resp = requestAPI('/api/v1/files/%s/' % urllib2.quote(folder), method='PUT')
  return resp != None and json_decode(resp)['data']['result']['success']

def createFolders(folder):
  # No recursive mkdir on the player, so create each level (the storage root always exists)
  parts = folder.split('/')
  for i in range(2, len(parts) + 1):
    if not createFolder('/'.join(parts[:i])):
      return False
  return True

def uploadFile(folder, name, data):
  boundary = '----NodelUpload7d4a1c'
  # built from byte strings so binary data is never decoded
  body = ('--' + boundary + '\r\n' +
          'Content-Disposition: form-data; name="file"; filename="' + name.encode('utf-8') + '"\r\n' +
          'Content-Type: application/octet-stream\r\n\r\n' +
          data + '\r\n--' + boundary + '--\r\n')

  resp = requestAPI('/api/v1/files/%s/' % urllib2.quote(folder), method='PUT', body=body, contentType='multipart/form-data; boundary=' + boundary)
  return resp != None and json_decode(resp)['data']['result']['success']

@local_action({'title': 'List', 'group': 'Files', 'schema': {'type': 'string', 'title': 'Folder on player', 'hint': 'sd'}})
def ListFiles(arg=None):
  folder = cleanPath(arg) or 'sd'
  resp = requestAPI('/api/v1/files/%s/' % urllib2.quote(folder), method='GET')
  if resp == None:
    return

  # json_decode objects only support get(key), so index directly
  files = json_decode(resp)['data']['result']['files']
  local_event_Files.emit([{'name': f['name'], 'type': f['type'], 'size': f['stat']['size'] if f['type'] == 'file' else 0} for f in files])

@local_action({'title': 'Upload', 'group': 'Files', 'schema': {'type': 'object', 'properties': {
  'source':      {'title': 'File or folder in this node folder', 'type': 'string', 'order': 1},
  'destination': {'title': 'Folder on player', 'type': 'string', 'hint': 'sd', 'order': 2}}}})
def Upload(arg):
  source = nodeFolderPath(arg['source'])
  destination = cleanPath(arg.get('destination')) or 'sd'

  if source == None or not os.path.exists(source):
    warn(0, 'Upload: source not found in node folder: %s' % arg['source'])
    return

  if not createFolders(destination):
    warn(0, 'Upload: could not create %s on player' % destination)
    return

  count = 0
  if os.path.isfile(source):
    f = open(source, 'rb')
    try:
      data = f.read()
    finally:
      f.close()

    if not uploadFile(destination, os.path.basename(source), data):
      warn(0, 'Upload: failed for %s' % source)
      return
    count = 1

  else:
    # folder: keep its structure under destination (named after the source folder)
    base = destination + '/' + os.path.basename(source.rstrip('/\\'))
    if not createFolders(base):
      warn(0, 'Upload: could not create %s on player' % base)
      return

    for root, dirs, names in os.walk(source):
      relative = cleanPath(root[len(source):])
      target = base + ('/' + relative if relative else '')
      if relative and not createFolders(target):
        warn(0, 'Upload: could not create %s on player' % target)
        return

      for name in names:
        f = open(os.path.join(root, name), 'rb')
        try:
          data = f.read()
        finally:
          f.close()

        if not uploadFile(target, name, data):
          warn(0, 'Upload: failed for %s/%s' % (target, name))
          return
        count += 1

  info(0, 'Upload: %s file(s) sent to %s' % (count, destination))
  ListFiles.call(destination)

@local_action({'title': 'Download', 'group': 'Files', 'schema': {'type': 'object', 'properties': {
  'path':        {'title': 'File on player', 'type': 'string', 'hint': 'sd/autorun.brs', 'order': 1},
  'destination': {'title': 'Folder in this node folder', 'type': 'string', 'hint': 'downloads', 'order': 2}}}})
def Download(arg):
  path = cleanPath(arg['path'])
  folder = nodeFolderPath(arg.get('destination') or 'downloads')
  if folder == None or not path:
    warn(0, 'Download: invalid path or destination')
    return

  size = downloadFile(path, folder)
  if size != None:
    info(0, 'Download: %s bytes saved to %s' % (size, os.path.join(folder, path.split('/')[-1])))

def downloadFile(path, folder):
  # Saves one player file into a local folder, returns its size (or None on failure)
  data = requestAPI('/api/v1/files/%s?contents&stream' % urllib2.quote(path), method='GET')
  if data == None:
    return

  if not os.path.isdir(folder):
    os.makedirs(folder)

  f = open(os.path.join(folder, path.split('/')[-1]), 'wb')
  try:
    f.write(data)
  finally:
    f.close()
  return len(data)

def downloadFolder(path, folder):
  # Recursive; returns (files saved, files failed)
  resp = requestAPI('/api/v1/files/%s/' % urllib2.quote(path), method='GET')
  if resp == None:
    return 0, 1

  saved, failed = 0, 0
  for item in json_decode(resp)['data']['result']['files']:
    child = path + '/' + item['name']

    if item['type'] == 'file':
      if downloadFile(child, folder) == None:
        failed += 1
      else:
        saved += 1
    else:
      s, f = downloadFolder(child, os.path.join(folder, item['name']))
      saved, failed = saved + s, failed + f
  return saved, failed

@local_action({'title': 'Download Folder', 'group': 'Files', 'schema': {'type': 'object', 'properties': {
  'path':        {'title': 'Folder on player', 'type': 'string', 'hint': 'sd', 'order': 1},
  'destination': {'title': 'Folder in this node folder', 'type': 'string', 'hint': 'downloads', 'order': 2}}}})
def DownloadFolder(arg):
  path = cleanPath(arg.get('path')) or 'sd'
  folder = nodeFolderPath(arg.get('destination') or 'downloads')
  if folder == None:
    warn(0, 'Download: invalid destination')
    return

  saved, failed = downloadFolder(path, folder)
  info(0, 'Download Folder: %s file(s) saved to %s, %s failed' % (saved, folder, failed))

### Playback (volume, mute, play/pause via the Nodel plugin running inside the show)

PLUGIN_PORT = 8081
PLUGIN_FILE = 'plugin/Nodel.brs'
PLUGIN_POLL_INTERVAL = 10 # seconds

def requestPlugin(path):
  if is_blank(local_event_IPAddress.getArg()):
    return

  # Media is 'none' while the plugin is unreachable, so it also tells us when to log (once per outage, not per poll)
  try:
    resp = readAndClose(lambda: urllib2.urlopen('http://%s:%s%s' % (local_event_IPAddress.getArg(), PLUGIN_PORT, path)))
    if local_event_Media.getArg() == 'none':
      info(0, 'Plugin reachable again')
    return resp
  except (Exception, Throwable), e:
    if local_event_Media.getArg() != 'none':
      warn(0, 'Plugin not reachable (will keep trying quietly): %s' % e)
    local_event_Media.emit('none')

_duration = 0 # milliseconds, of the video playing now (0 = none)

def formatClock(ms):
  seconds = int(ms / 1000)
  if seconds >= 3600:
    return '%d:%02d:%02d' % (seconds / 3600, (seconds % 3600) / 60, seconds % 60)
  return '%d:%02d' % (seconds / 60, seconds % 60)

def applyPluginStatus(resp):
  if resp == None:
    return

  status = json_decode(resp)
  local_event_Volume.emit(status['volume'])
  local_event_Mute.emit('On' if status['muted'] else 'Off')

  # several zones are summarised by the first one playing video or audio, else the first zone
  chosen = None
  for zone in status['zones']:
    if chosen == None or (zone['media'] in ('video', 'audio') and chosen['media'] not in ('video', 'audio')):
      chosen = zone

  if chosen == None:
    local_event_Media.emit('none')
    return

  local_event_Media.emit(chosen['media'] or 'none')
  local_event_Playback.emit('Off' if chosen['paused'] else 'On')
  local_event_State.emit(chosen['state'])
  # how far through the video (only video reports a length)
  global _duration
  _duration = chosen['duration'] or 0
  if _duration > 0:
    position = min(chosen['position'] or 0, _duration)
    local_event_Progress.emit(int(round(100.0 * position / _duration)))
    local_event_Elapsed.emit(formatClock(position))
    local_event_Remaining.emit('-' + formatClock(_duration - position))
  else:
    local_event_Progress.emit(0)
    local_event_Elapsed.emit('')
    local_event_Remaining.emit('')

  names = [s['name'] for s in (chosen['states'] or [])] # older plugin versions have no state list
  names.sort(lambda a, b: cmp(a.lower(), b.lower())) # the player reports them in no particular order
  local_event_States.emit([{'key': n, 'value': n} for n in names])

@local_action({'title': 'Get Playback', 'group': 'Playback'})
def GetPlayback():
  resp = requestPlugin('/status')
  applyPluginStatus(resp)
  if resp == None:
    autoInstallPlugin()

@local_action({'title': 'Volume', 'group': 'Playback', 'schema': {'type': 'integer', 'min': 0, 'max': 100}})
def Volume(arg):
  applyPluginStatus(requestPlugin('/volume?level=%s' % int(arg)))

@local_action({'title': 'Mute', 'group': 'Playback', 'schema': {'type': 'string', 'enum': ['On', 'Off']}})
def Mute(arg):
  applyPluginStatus(requestPlugin('/mute?state=%s' % ('true' if arg == 'On' else 'false')))

@local_action({'title': 'Playback', 'group': 'Playback', 'desc': 'On = play, Off = pause', 'schema': {'type': 'string', 'enum': ['On', 'Off']}})
def Playback(arg):
  applyPluginStatus(requestPlugin('/playback?state=%s' % ('play' if arg == 'On' else 'pause')))

@local_action({'title': 'State', 'group': 'Playback', 'desc': 'Jump to a media state (content) of the show, by name', 'schema': {'type': 'string'}})
def State(arg):
  applyPluginStatus(requestPlugin('/state?name=%s' % urllib2.quote(arg)))

@local_action({'title': 'Refresh Page', 'group': 'Playback', 'desc': 'Reload the web page when the show is displaying HTML'})
def RefreshPage():
  applyPluginStatus(requestPlugin('/refresh'))

@local_action({'title': 'Seek', 'group': 'Playback', 'desc': 'Scrub the playing video to a point, in percent', 'schema': {'type': 'integer', 'min': 0, 'max': 100}})
def Seek(arg):
  if _duration <= 0:
    warn(0, 'Seek: no video is playing')
    return

  applyPluginStatus(requestPlugin('/seek?position=%s' % int(_duration * float(arg) / 100)))

# polled quickly while a video or audio is playing (to move the progress bar), slowly otherwise
_lastPluginPoll = 0

def pollPlayback():
  global _lastPluginPoll
  if local_event_Media.getArg() in ('video', 'audio') or system_clock() - _lastPluginPoll >= PLUGIN_POLL_INTERVAL * 1000:
    _lastPluginPoll = system_clock()
    GetPlayback.call()

Timer(lambda: pollPlayback(), 2, 5)

# Installs the plugin without BA:connected: Plugin code is appended to the player's autoplugins.brs, and the
# show's autoplay file is told to load it. A later BA:connected publish removes it (install again afterwards).
def sha1Hex(data):
  return hashlib.sha1(data).hexdigest()

def poolUpload(data):
  # pool/<second last char>/<last char>/sha1-<hash>, returns (hash, link) or None
  hash = sha1Hex(data)
  folder = 'sd/pool/%s/%s' % (hash[-2], hash[-1])
  if not createFolders(folder) or not uploadFile(folder, 'sha1-' + hash, data):
    return
  return hash, 'pool/%s/%s/sha1-%s' % (hash[-2], hash[-1], hash)

def readPoolFile(link):
  return requestAPI('/api/v1/files/sd/%s?contents&stream' % urllib2.quote(link), method='GET')

@local_action({'title': 'Install Plugin', 'group': 'Playback', 'schema': {'type': 'boolean', 'title': 'Reboot afterwards (needed to start it)'}})
def InstallPlugin(arg=False):
  if installPlugin() != None and arg == True:
    Reboot.call()

# Returns None on failure, True if anything on the player had to change (a reboot is needed to start the plugin),
# False if the plugin was already fully in place
def installPlugin():
  path = nodeFolderPath(PLUGIN_FILE)
  if path == None or not os.path.isfile(path):
    warn(0, 'Install Plugin: %s not found in node folder' % PLUGIN_FILE)
    return

  f = open(path, 'rb')
  try:
    plugin = f.read().replace('\r\n', '\n')
  finally:
    f.close()

  resp = requestAPI('/api/v1/files/sd/local-sync.json?contents&stream', method='GET')
  if resp == None:
    return

  sync = json_decode(resp)
  entries, autoplugins, changed = [], None, False
  for f in sync['files']['download']:
    entry = {'hash': {'hex': f['hash']['hex'], 'method': 'SHA1'}, 'link': f['link'], 'name': f['name'], 'size': f['size']}
    if f.get('group'):
      entry['group'] = f.get('group')

    if f['name'] == 'autoplugins.brs' or (f['name'].startswith('autoplay-') and f['name'].endswith('.json')):
      current = readPoolFile(f['link'])
      if current == None:
        return

      if f['name'] == 'autoplugins.brs':
        # the plugin's first line marks where it starts, so an older copy is cut out and replaced (updates too)
        start = current.find(plugin.split('\n')[0])
        base = current[:start] if start >= 0 else current
        data = base.rstrip('\r\n') + '\n\n' + plugin
      elif '"name": "Nodel"' in current:
        data = current
      elif '"scriptPlugins": []' in current:
        data = current.replace('"scriptPlugins": []', '"scriptPlugins": [{"name": "Nodel"}]')
      else:
        data = current.replace('"scriptPlugins": [', '"scriptPlugins": [{"name": "Nodel"}, ')

      if data != current:
        pooled = poolUpload(data)
        if pooled == None:
          warn(0, 'Install Plugin: could not upload %s' % f['name'])
          return
        entry['hash']['hex'], entry['link'], entry['size'] = pooled[0], pooled[1], len(data)
        changed = True

      if f['name'] == 'autoplugins.brs':
        autoplugins = data

    entries.append(entry)

  if autoplugins == None:
    warn(0, 'Install Plugin: no autoplugins.brs in the show (publish a show from BA:connected first)')
    return

  if changed:
    newSync = json_encode({'files': {'delete': sync['files']['delete'], 'download': entries, 'ignore': sync['files']['ignore']}, 'meta': sync['meta']}).encode('utf-8')
    if not uploadFile('sd', 'local-sync.json', newSync):
      warn(0, 'Install Plugin: could not upload local-sync.json')
      return

  # the player only copies script files to its root during its own sync, so write the root copy directly
  if requestAPI('/api/v1/files/sd/autoplugins.brs?contents&stream', method='GET') != autoplugins:
    if not uploadFile('sd', 'autoplugins.brs', autoplugins):
      warn(0, 'Install Plugin: could not write autoplugins.brs')
      return
    changed = True

  info(0, 'Install Plugin: %s' % ('installed' if changed else 'already installed'))
  return changed

# Optional: when the plugin is missing (for example after a BA:connected publish) install it and reboot the player
AUTO_INSTALL_RETRY = 1800 # seconds between attempts, so a plugin that will not start can not reboot the player in a loop
_lastAutoInstall = 0

def autoInstallPlugin(force=False):
  # force skips the retry wait (used right after a publish was detected)
  global _lastAutoInstall
  if not param_autoInstall or is_blank(local_event_IPAddress.getArg()):
    return

  if not force and system_clock() - _lastAutoInstall < AUTO_INSTALL_RETRY * 1000:
    return

  # only judge the plugin missing while the player itself is answering (not rebooting)
  if CheckHealth() == None:
    return

  _lastAutoInstall = system_clock()
  installed = installPlugin()
  if installed == True:
    warn(0, 'Plugin was missing: installed it, rebooting the player to start it')
    Reboot.call()
  elif installed == False:
    # already in place but not answering, most likely still starting up: look again in a minute
    _lastAutoInstall = system_clock() - (AUTO_INSTALL_RETRY - 60) * 1000

# A BA:connected publish rewrites autorun.brs and filesToPublish.json on the player (and removes the plugin). The local
# DWS has no change notification, so watch those files' modified times, and once they stop changing check the plugin.
PUBLISH_WATCH_INTERVAL = 30 # seconds
_publishStamp = None
_publishPending = False

local_event_ShowPublished = LocalEvent({'group': 'Files', 'order': 2, 'title': 'Show published', 'desc': 'When a new show was last detected on the player', 'schema': {'type': 'string'}})

def watchPublish():
  global _publishStamp, _publishPending
  if not param_autoInstall or is_blank(local_event_IPAddress.getArg()):
    return

  resp = requestAPI('/api/v1/files/sd/', method='GET')
  if resp == None:
    return # player busy or rebooting: keep the last known stamp

  stamp = []
  for f in json_decode(resp)['data']['result']['files']:
    if f['name'] in ('autorun.brs', 'filesToPublish.json'):
      stamp.append('%s:%s' % (f['name'], f['stat']['mtimeMs']))
  stamp = ' '.join(stamp)

  if _publishStamp == None: # first look after the node starts: just remember it
    _publishStamp = stamp
    return

  if stamp != _publishStamp:
    _publishStamp = stamp
    _publishPending = True # the publish may still be writing, so wait for a quiet interval
    info(0, 'New show published, will check the plugin once the files settle')
    local_event_ShowPublished.emit(str(date_now()))
    return

  if _publishPending:
    _publishPending = False
    autoInstallPlugin(True)

Timer(lambda: watchPublish(), PUBLISH_WATCH_INTERVAL, 15)

### Status

local_event_LastContactDetect = LocalEvent({'group': 'Status', 'order': 99999+next_seq(), 'title': 'Last contact detect', 'schema': {'type': 'string'}})
local_event_Status = LocalEvent({'group': 'Status', 'order': 99999+next_seq(), 'schema': {'type': 'object', 'properties': {
  'level':   {'type': 'integer', 'order': 1},
  'message': {'type': 'string',  'order': 2}}}})

def CheckHealth():
  resp = requestAPI('/api/v1/health/')
  if resp == None:
    return

  global _lastReceive
  _lastReceive = system_clock()

  return json_decode(resp)['data']['result']['status']

@local_action({'title': 'Poll', 'group': 'Status'})
def StatusCheck():
  health = CheckHealth()

  diff = (system_clock() - _lastReceive) / 1000.0 # in secs

  if diff > STATUS_CHECK_INTERVAL:
    previous_contact_value = local_event_LastContactDetect.getArg()

    if previous_contact_value == None:
      message = 'Never seen'
    else:
      previous_contact = date_parse(previous_contact_value)
      message = 'Missing %s' % FormatPeriod(previous_contact)
    local_event_Status.emit({'level': 2, 'message': message})

  else:
    local_event_LastContactDetect.emit(str(date_now()))

    if health == 'active':
      local_event_Status.emit({'level': 0, 'message': 'OK'})
    else:
      local_event_Status.emit({'level': 1, 'message': 'Health: %s' % health})

Timer(lambda: StatusCheck.call(), STATUS_CHECK_INTERVAL, 5)

def FormatPeriod(date):
  """Takes in a date object and returns the phrase to be displayed in the dashboard"""

  if date == None:
    return 'for unknown period'

  time_difference = (date_now().getMillis() - date.getMillis()) / 1000 / 60 # in mins

  if time_difference < 0:
    return 'never ever'
  elif time_difference == 0:
    return 'for <1 min'
  elif time_difference < 60:
    return 'for <%s mins' % time_difference
  elif time_difference < 60*24:
    return 'since %s' % date.toString('h:mm:ss a')
  else:
    return 'since %s' % date.toString('E d-MMM h:mm:ss a')

### Logging

local_event_LogLevel = LocalEvent({'group': 'Debug', 'order': 100000 + next_seq(), 'desc': 'Use this to ramp up the logging (with indentation)', 'schema': {'type': 'integer'}})

@local_action({'group': 'Debug', 'title': '+', 'order': 100000 + next_seq() })
def increaseLogLevel():
  local_event_LogLevel.emit((local_event_LogLevel.getArg() or 0) + 1)

@local_action({'group': 'Debug', 'title': '-', 'order': 100000 + next_seq() })
def decreaseLogLevel():
  local_event_LogLevel.emit((local_event_LogLevel.getArg() or 0) - 1)

def info(level, msg):
  if (local_event_LogLevel.getArg() or 0) >= level:
    console.info(('  ' * level) + msg)

def error(level, msg):
  if (local_event_LogLevel.getArg() or 0) >= level:
    console.error(('  ' * level) + msg)

def warn(level, msg):
  if (local_event_LogLevel.getArg() or 0) >= level:
    console.warn(('  ' * level) + msg)

def log(level, msg):
  if (local_event_LogLevel.getArg() or 0) >= level:
    console.log(('  ' * level) + msg)

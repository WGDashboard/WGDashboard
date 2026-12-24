import logging
import random, shutil, sqlite3, configparser, hashlib, ipaddress, json, os, secrets, subprocess
import time, re, uuid, bcrypt, psutil, pyotp, threading
import traceback
from functools import wraps
from urllib.parse import unquote
from uuid import uuid4
from zipfile import ZipFile
from datetime import datetime, timedelta

import sqlalchemy
from flask import Flask, request, render_template, session, send_file, current_app, g
from flask_cors import CORS
from icmplib import ping, traceroute
from flask.json.provider import DefaultJSONProvider
from itertools import islice

from sqlalchemy import RowMapping

from modules.Utilities import (
    RegexMatch, StringToBoolean, ValidateDNSAddress,
    GenerateWireguardPublicKey, GenerateWireguardPrivateKey,
    RenderSandboxedTemplate
)
from packaging import version
from modules.Email import EmailSender
from modules.DashboardLogger import DashboardLogger
from modules.PeerJob import PeerJob
from modules.SystemStatus import SystemStatus
from modules.PeerShareLinks import PeerShareLinks
from modules.PeerJobs import PeerJobs
from modules.DashboardConfig import DashboardConfig
from modules.WireguardConfiguration import WireguardConfiguration
from modules.AmneziaConfiguration import AmneziaConfiguration
from modules.DashboardOIDC import DashboardOIDC

from client import createClientBlueprint

from logging.config import dictConfig

from modules.DashboardClients import DashboardClients
from modules.DashboardAdmins import DashboardAdmins
from modules.DashboardPlugins import DashboardPlugins
from modules.DashboardWebHooks import DashboardWebHooks
from modules.NewConfigurationTemplates import NewConfigurationTemplates

class CustomJsonEncoder(DefaultJSONProvider):
    def __init__(self, app):
        super().__init__(app)

    def default(self, o):
        if callable(getattr(o, "toJson", None)):
            return o.toJson()
        if type(o) is RowMapping:
            return dict(o)
        if type(o) is datetime:
            return o.strftime("%Y-%m-%d %H:%M:%S")
        return super().default(self)



'''
Response Object
'''
def ResponseObject(status=True, message=None, data=None, status_code = 200) -> Flask.response_class:
    response = Flask.make_response(app, {
        "status": status,
        "message": message,
        "data": data
    })
    response.status_code = status_code
    response.content_type = "application/json"
    return response

def require_fields(*fields):
    """Decorator that validates required fields in request.json."""
    def decorator(f):
        @wraps(f)
        def decorated(*args, **kwargs):
            data = request.json
            if data is None:
                return ResponseObject(False, "Request body must be JSON", status_code=400)
            missing = [field for field in fields if field not in data]
            if missing:
                return ResponseObject(False, f"Missing required fields: {', '.join(missing)}", status_code=400)
            return f(*args, **kwargs)
        return decorated
    return decorator

'''
Flask App
'''
_, APP_PREFIX_INIT = DashboardConfig().GetConfig("Server", "app_prefix")
app = Flask("WGDashboard",
            template_folder=os.path.abspath("./static/dist/WGDashboardAdmin"),
            static_folder=os.path.abspath("./static/dist/WGDashboardAdmin"),
            static_url_path=APP_PREFIX_INIT if APP_PREFIX_INIT else '')

def peerInformationBackgroundThread():
    global WireguardConfigurations
    app.logger.info("Background Thread #1 Started")
    app.logger.info("Background Thread #1 PID:" + str(threading.get_native_id()))
    delay = 6
    time.sleep(10)
    while True:
        with app.app_context():
            try:
                curKeys = list(WireguardConfigurations.keys())
                for name in curKeys:
                    if name in WireguardConfigurations.keys() and WireguardConfigurations.get(name) is not None:
                        c = WireguardConfigurations.get(name)
                        if c.getStatus():
                            c.getPeersLatestHandshake()
                            c.getPeersTransfer()
                            c.getPeersEndpoint()
                            c.getPeers()
                            if DashboardConfig.GetConfig('WireGuardConfiguration', 'peer_tracking')[1] is True:
                                print("[WGDashboard] Tracking Peers")
                                if delay == 6:
                                    if c.configurationInfo.PeerTrafficTracking:
                                        c.logPeersTraffic()
                                    if c.configurationInfo.PeerHistoricalEndpointTracking:
                                        c.logPeersHistoryEndpoint()
                            c.getRestrictedPeersList()
            except Exception as e:
                app.logger.error(f"[WGDashboard] Background Thread #1 Error", e)

        if delay == 6:
            delay = 1
        else:
            delay += 1
        time.sleep(10)

def peerJobScheduleBackgroundThread():
    with app.app_context():
        app.logger.info(f"Background Thread #2 Started")
        app.logger.info(f"Background Thread #2 PID:" + str(threading.get_native_id()))
        time.sleep(10)
        while True:
            try:
                AllPeerJobs.runJob()
                time.sleep(180)
            except Exception as e:
                app.logger.error("Background Thread #2 Error", e)

def gunicornConfig():
    _, app_ip = DashboardConfig.GetConfig("Server", "app_ip")
    _, app_port = DashboardConfig.GetConfig("Server", "app_port")
    return app_ip, app_port

def ProtocolsEnabled() -> list[str]:
    from shutil import which
    protocols = []
    if which('awg') is not None and which('awg-quick') is not None:
        protocols.append("awg")
    if which('wg') is not None and which('wg-quick') is not None:
        protocols.append("wg")
    return protocols

def InitWireguardConfigurationsList(startup: bool = False):
    if os.path.exists(DashboardConfig.GetConfig("Server", "wg_conf_path")[1]):
        confs = os.listdir(DashboardConfig.GetConfig("Server", "wg_conf_path")[1])
        confs.sort()
        for i in confs:
            if RegexMatch("^(.{1,}).(conf)$", i):
                i = i.replace('.conf', '')
                try:
                    if i in WireguardConfigurations.keys():
                        if WireguardConfigurations[i].configurationFileChanged():
                            with app.app_context():
                                WireguardConfigurations[i] = WireguardConfiguration(DashboardConfig, AllPeerJobs, AllPeerShareLinks, DashboardWebHooks, i)
                    else:
                        with app.app_context():
                            WireguardConfigurations[i] = WireguardConfiguration(DashboardConfig, AllPeerJobs, AllPeerShareLinks, DashboardWebHooks, i, startup=startup)
                except WireguardConfiguration.InvalidConfigurationFileException as e:
                    app.logger.error(f"{i} have an invalid configuration file.")

    if "awg" in ProtocolsEnabled():
        confs = os.listdir(DashboardConfig.GetConfig("Server", "awg_conf_path")[1])
        confs.sort()
        for i in confs:
            if RegexMatch("^(.{1,}).(conf)$", i):
                i = i.replace('.conf', '')
                try:
                    if i in WireguardConfigurations.keys():
                        if WireguardConfigurations[i].configurationFileChanged():
                            with app.app_context():
                                WireguardConfigurations[i] = AmneziaConfiguration(DashboardConfig, AllPeerJobs, AllPeerShareLinks, DashboardWebHooks, i)
                    else:
                        with app.app_context():
                            WireguardConfigurations[i] = AmneziaConfiguration(DashboardConfig, AllPeerJobs, AllPeerShareLinks, DashboardWebHooks, i, startup=startup)
                except WireguardConfiguration.InvalidConfigurationFileException as e:
                    app.logger.error(f"{i} have an invalid configuration file.")

def startThreads():
    bgThread = threading.Thread(target=peerInformationBackgroundThread, daemon=True)
    bgThread.start()
    scheduleJobThread = threading.Thread(target=peerJobScheduleBackgroundThread, daemon=True)
    scheduleJobThread.start()

dictConfig({
    'version': 1,
    'formatters': {'default': {
        'format': '[%(asctime)s] [%(levelname)s] in [%(module)s] %(message)s',
    }},
    'root': {
        'level': 'INFO'
    }
})


WireguardConfigurations: dict[str, WireguardConfiguration] = {}
CONFIGURATION_PATH = os.getenv('CONFIGURATION_PATH', '.')
# Local patch version, displayed on the sign in page (used to verify what the browser runs)
DASHBOARD_BUILD = os.getenv('WGD_BUILD_TAG', '2026-11-10-b')

app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 5206928


def GetApplicationSecretKey() -> str:
    """Return a stable secret key so that sessions survive a restart of the dashboard.

    Order: WGD_SECRET_KEY environment variable, then a 0600 file stored next to
    wg-dashboard.ini (the persistent /data directory in Docker), then a random key
    as a last resort (read-only file system).
    """
    fromEnv = os.getenv('WGD_SECRET_KEY')
    if fromEnv is not None and len(fromEnv.strip()) >= 32:
        return fromEnv.strip()
    keyPath = os.path.join(os.path.dirname(os.path.realpath(DashboardConfig.ConfigurationFilePath)), '.secret_key')
    try:
        if os.path.exists(keyPath):
            existing = open(keyPath, 'r').read().strip()
            if len(existing) >= 32:
                return existing
        newKey = secrets.token_urlsafe(48)
        fd = os.open(keyPath, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, 'w') as f:
            f.write(newKey)
        app.logger.info(f"[WGDashboard] Session secret key stored in {keyPath}")
        return newKey
    except Exception as e:
        app.logger.warning(f"[WGDashboard] Cannot persist the session secret key ({e}): sessions will not survive a restart")
        return secrets.token_urlsafe(32)


app.secret_key = GetApplicationSecretKey()
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
if os.getenv('WGD_COOKIE_SECURE', '0').strip().lower() in ('1', 'true', 'yes'):
    app.config['SESSION_COOKIE_SECURE'] = True
app.permanent_session_lifetime = timedelta(days=7)
app.json = CustomJsonEncoder(app)
with app.app_context():
    SystemStatus = SystemStatus()
    DashboardConfig = DashboardConfig()
    DashboardAdmins: DashboardAdmins = DashboardAdmins(DashboardConfig)
    EmailSender = EmailSender(DashboardConfig)
    AllPeerShareLinks: PeerShareLinks = PeerShareLinks(DashboardConfig, WireguardConfigurations)
    AllPeerJobs: PeerJobs = PeerJobs(DashboardConfig, WireguardConfigurations, AllPeerShareLinks)
    DashboardLogger: DashboardLogger = DashboardLogger()
    DashboardPlugins: DashboardPlugins = DashboardPlugins(app, WireguardConfigurations)
    DashboardWebHooks: DashboardWebHooks = DashboardWebHooks(DashboardConfig)
    NewConfigurationTemplates: NewConfigurationTemplates = NewConfigurationTemplates()
    InitWireguardConfigurationsList(startup=True)
    DashboardClients: DashboardClients = DashboardClients(WireguardConfigurations)
    AdminOIDC = DashboardOIDC("Admin")
    app.register_blueprint(createClientBlueprint(WireguardConfigurations, DashboardConfig, DashboardClients))

_, APP_PREFIX = DashboardConfig.GetConfig("Server", "app_prefix")
cors = CORS(app, resources={rf"{APP_PREFIX}/api/*": {
    "origins": "*",
    "methods": "DELETE, POST, GET, OPTIONS",
    "allow_headers": ["Content-Type", "wg-dashboard-apikey"]
}})
_, app_ip = DashboardConfig.GetConfig("Server", "app_ip")
_, app_port = DashboardConfig.GetConfig("Server", "app_port")
_, WG_CONF_PATH = DashboardConfig.GetConfig("Server", "wg_conf_path")

'''
API Routes
'''

@app.before_request
def auth_req():
    if request.method.lower() == 'options':
        return ResponseObject(True)        

    g.api_key_authenticated = False
    authenticationRequired = DashboardConfig.GetConfig("Server", "auth_req")[1]
    d = request.headers
    if authenticationRequired:
        apiKey = d.get('wg-dashboard-apikey')
        apiKeyEnabled = DashboardConfig.GetConfig("Server", "dashboard_api_key")[1]
        if apiKey is not None and len(apiKey) > 0 and apiKeyEnabled:
            apiKeyExist = len(list(filter(lambda x : x.Key == apiKey, DashboardConfig.DashboardAPIKeys))) == 1
            # Never write the key itself to the access log
            DashboardLogger.log(str(request.url), str(request.remote_addr),
                                Message=f"API Key Access: {('true' if apiKeyExist else 'false')}")
            if not apiKeyExist:
                response = Flask.make_response(app, {
                    "status": False,
                    "message": "API Key does not exist",
                    "data": None
                })
                response.content_type = "application/json"
                response.status_code = 401
                response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
                response.headers["Pragma"] = "no-cache"
                return response
            g.api_key_authenticated = True
        else:
            appPrefix = APP_PREFIX if len(APP_PREFIX) > 0 else ''
            whiteList = [
                # f'/static/', 
                f'{appPrefix}/api/validateAuthentication', 
                f'{appPrefix}/api/authenticate', 
                # f'{appPrefix}/api/getDashboardConfiguration',
                f'{appPrefix}/api/getDashboardTheme', 
                f'{appPrefix}/api/getDashboardVersion', 
                f'{appPrefix}/api/sharePeer/get', 
                f'{appPrefix}/api/isTotpEnabled', 
                f'{appPrefix}/api/admins/totp/required',
                f'{appPrefix}/api/locale',
                f'{appPrefix}/api/oidc/providers',
                f'{appPrefix}/api/oidc/authenticate',
            ]
        

            if (    
                    ("username" not in session or session.get("role") != "admin")
                    and (f"{appPrefix}/" != request.path and f"{appPrefix}" != request.path)
                    and not request.path.startswith(f'{appPrefix}/client')
                    and not request.path.startswith(f'{appPrefix}/img')
                    and not request.path.startswith(f'{appPrefix}/json')
                    and not request.path.startswith(f'{appPrefix}/assets')
                    and request.path not in whiteList
            ):
                response = Flask.make_response(app, {
                    "status": False,
                    "message": "Unauthorized access.",
                    "data": None
                })
                response.content_type = "application/json"
                response.status_code = 401
                response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
                response.headers["Pragma"] = "no-cache"
                return response

            # The administrator row is the source of truth for an open session: an account that
            # has been deleted or disabled must lose its access at once, whether MFA is required
            # or not. Without this check a revoked user could keep calling the APIs (and even
            # re-enable the account) until the session cookie expires. Only local sign-ins have
            # an administrator row behind them (API key and OIDC sessions do not).
            if (session.get("role") == "admin" and session.get("admin_id") is not None
                    and session.get("signInMethod") == "local"):
                try:
                    currentAdmin = DashboardAdmins.GetAdmin(session.get("admin_id"))
                except Exception:
                    currentAdmin = None
                if currentAdmin is None or int(currentAdmin.get("Enabled") or 0) != 1:
                    session.clear()
                    response = Flask.make_response(app, {
                        "status": False,
                        "message": "Unauthorized access.",
                        "data": None
                    })
                    response.content_type = "application/json"
                    response.status_code = 401
                    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
                    response.headers["Pragma"] = "no-cache"
                    return response

            # MFA is mandatory only when the setting is enabled: a local administrator without a
            # verified TOTP can then reach nothing but the endpoints needed to enrol, and an
            # enrolled account must have proven the second factor *in this session*.
            if (DashboardConfig.GetConfig("Server", "require_mfa")[1]
                    and session.get("admin_id") is not None
                    and session.get("signInMethod") == "local"):
                try:
                    currentAdmin = DashboardAdmins.GetAdmin(session.get("admin_id"))
                    enrolled = currentAdmin is not None and bool(currentAdmin.get("TotpKey")) and \
                        int(currentAdmin.get("TotpVerified") or 0) == 1
                    if enrolled and not session.get("mfa_verified"):
                        # The account has MFA but this session never presented it: it was opened
                        # with the password alone, before the enrolment completed (possibly in
                        # another browser). Force a fresh sign-in, which requires the code.
                        session.clear()
                        response = Flask.make_response(app, {
                            "status": False,
                            "message": "This session must confirm multi-factor authentication again.",
                            "data": None,
                            "mfaReauthenticationRequired": True
                        })
                        response.content_type = "application/json"
                        response.status_code = 401
                        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
                        response.headers["Pragma"] = "no-cache"
                        return response
                    if (currentAdmin is not None and not enrolled
                            and not session.get("mfa_postponed")):
                        # The legacy Welcome_* routes are deliberately absent: this block only runs
                        # for sessions that already have an admin_id, and those routes write the
                        # wg-dashboard.ini account (SyncTotpFromConfig) — a pending administrator
                        # could otherwise overwrite the INI account's MFA. Sessions without an
                        # admin_id never reach this block, so they keep working.
                        allowedDuringSetup = [
                            f'{appPrefix}/api/admins/me',
                            f'{appPrefix}/api/admins/totp/start',
                            f'{appPrefix}/api/admins/totp/verify',
                            f'{appPrefix}/api/admins/totp/recoveryCodes',
                            f'{appPrefix}/api/admins/totp/postpone',
                            f'{appPrefix}/api/admins/totp/required',
                            # Signing in again must stay possible during the enrolment: if the
                            # authToken cookie is lost, the SPA is sent to the sign-in page and
                            # this gate would otherwise answer 403 to the login itself (loop).
                            f'{appPrefix}/api/authenticate',
                            f'{appPrefix}/api/signout',
                            f'{appPrefix}/api/validateAuthentication',
                            f'{appPrefix}/api/requireAuthentication',
                            f'{appPrefix}/api/getDashboardTheme',
                            f'{appPrefix}/api/getDashboardVersion',
                            f'{appPrefix}/api/isTotpEnabled',
                            f'{appPrefix}/api/locale',
                        ]
                        # The SPA shell and its static assets must always be served, otherwise the
                        # browser would display the raw 403 JSON instead of the enrolment page.
                        isSpaShell = request.path in (
                            f'{appPrefix}/', f'{appPrefix}', f'{appPrefix}/index.html',
                            f'{appPrefix}/favicon.ico', f'{appPrefix}/manifest.json')
                        if (request.path not in allowedDuringSetup
                                and not isSpaShell
                                and not request.path.startswith(f'{appPrefix}/assets')
                                and not request.path.startswith(f'{appPrefix}/img')
                                and not request.path.startswith(f'{appPrefix}/json')
                                and not request.path.startswith(f'{appPrefix}/client')):
                            response = Flask.make_response(app, {
                                "status": False,
                                "message": "Multi-factor authentication setup is required before using the dashboard.",
                                "data": None,
                                "mfaSetupRequired": True
                            })
                            response.content_type = "application/json"
                            response.status_code = 403
                            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
                            response.headers["Pragma"] = "no-cache"
                            return response
                except Exception as e:
                    # Fail closed: the gate exists to block accounts that have not enrolled, so a
                    # lookup failure must not let the request through.
                    app.logger.error(f"[WGDashboard] Cannot check the MFA state of the current administrator: {e}")
                    response = Flask.make_response(app, {
                        "status": False,
                        "message": "The MFA state of this administrator cannot be verified.",
                        "data": None
                    })
                    response.content_type = "application/json"
                    response.status_code = 503
                    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
                    response.headers["Pragma"] = "no-cache"
                    return response

@app.route(f'{APP_PREFIX}/api/handshake', methods=["GET", "OPTIONS"])
def API_Handshake():
    return ResponseObject(True)

@app.get(f'{APP_PREFIX}/api/validateAuthentication')
def API_ValidateAuthentication():
    token = request.cookies.get("authToken")
    if DashboardConfig.GetConfig("Server", "auth_req")[1]:
        if token is None or token == "" or "username" not in session or session["username"] != token:
            return ResponseObject(False, "Invalid authentication.")
    return ResponseObject(True)

@app.get(f'{APP_PREFIX}/api/requireAuthentication')
def API_RequireAuthentication():
    return ResponseObject(data=DashboardConfig.GetConfig("Server", "auth_req")[1])

# OIDC for Admin
@app.get(f'{APP_PREFIX}/api/oidc/providers')
def API_OIDC_GetProviders():
    _, oidc = DashboardConfig.GetConfig("OIDC", "admin_enable")
    if not oidc:
        return ResponseObject(status=False, message="OIDC is disabled")
    
    return ResponseObject(data=AdminOIDC.GetProviders())

@app.post(f'{APP_PREFIX}/api/oidc/authenticate')
def API_OIDC_Authenticate():
    _, oidc = DashboardConfig.GetConfig("OIDC", "admin_enable")
    if not oidc:
        return ResponseObject(False, "OIDC is disabled")

    requestData = request.get_json()
    status, data = AdminOIDC.VerifyToken(**requestData)
    if not status:
        return ResponseObject(False, "OIDC Authentication Failed. Reason: " + data)
    session['role'] = 'admin'
    # An OIDC session is not a local account: drop any administrator identity left behind by a
    # previous local sign-in in the same browser. Otherwise /api/admins/me reports that account
    # (with its MFA state) and deleting or disabling it would revoke this unrelated OIDC session.
    session.pop('admin_id', None)
    session.pop('admin_username', None)
    session.pop('mfa_postponed', None)
    authToken = hashlib.sha256(f'${data['sid']}{datetime.now()}{app.secret_key}'.encode()).hexdigest()
    session['username'] = authToken
    session['signInMethod'] = 'OIDC'
    session['signInPayload'] = {
        "Provider": requestData.get('provider'),
        "Payload": data
    }
    resp = ResponseObject()
    resp.set_cookie('authToken', authToken)
    return resp
    

# In-memory brute force protection for the sign in form:
# {attemptKey: (failures, lastAttempt, lockedUntil)}
# The map is bounded on purpose: an unauthenticated caller must not be able to grow it by
# submitting a different (nonexistent) username on every request.
LOGIN_ATTEMPTS: dict = {}
LOGIN_ATTEMPTS_MAX = 2000        # distinct (username, IP) keys kept in memory
LOGIN_ATTEMPTS_WINDOW = 60       # seconds after which a failure counter is forgotten
LOGIN_ATTEMPTS_LOCK = 60         # seconds a locked key stays locked
LOGIN_ATTEMPTS_THRESHOLD = 5     # failures allowed before the lock
# gunicorn serves the sign-in with worker threads: the map is read-modify-written, so the
# counter updates must be serialised (the lock is re-entrant for PruneLoginAttempts()).
LOGIN_ATTEMPTS_MUTEX = threading.RLock()


def PruneLoginAttempts(now: datetime | None = None) -> None:
    """Keep the brute-force map bounded: expired entries first, then the oldest ones.

    Called on every sign-in attempt, but it costs nothing until the map reaches its cap.
    """
    with LOGIN_ATTEMPTS_MUTEX:
        if len(LOGIN_ATTEMPTS) <= LOGIN_ATTEMPTS_MAX:
            return
        current = now or datetime.now()
        for key, (failures, lastAttempt, lockedUntil) in list(LOGIN_ATTEMPTS.items()):
            lockExpired = lockedUntil is None or lockedUntil <= current
            if lockExpired and (current - lastAttempt).total_seconds() >= LOGIN_ATTEMPTS_WINDOW:
                LOGIN_ATTEMPTS.pop(key, None)
        overflow = len(LOGIN_ATTEMPTS) - LOGIN_ATTEMPTS_MAX
        if overflow > 0:
            # Still flooded: drop the least recently used keys, the lock is a defence in depth
            # and the rate-limited keys are re-created on the next attempt anyway.
            for key, _ in sorted(LOGIN_ATTEMPTS.items(), key=lambda item: item[1][1])[:overflow]:
                LOGIN_ATTEMPTS.pop(key, None)


@app.post(f'{APP_PREFIX}/api/authenticate')
def API_AuthenticateLogin():
    data = request.get_json()
    if not DashboardConfig.GetConfig("Server", "auth_req")[1]:
        return ResponseObject(True, DashboardConfig.GetConfig("Other", "welcome_session")[1])
    
    if getattr(g, 'api_key_authenticated', False):
        authToken = hashlib.sha256(f"{request.headers.get('wg-dashboard-apikey')}{datetime.now()}".encode()).hexdigest()
        session['role'] = 'admin'
        session['username'] = authToken
        resp = ResponseObject(True, DashboardConfig.GetConfig("Other", "welcome_session")[1])
        resp.set_cookie("authToken", authToken)
        session.permanent = True
        return resp
    username = str(data.get('username', '')).strip()
    password = str(data.get('password', ''))
    totpCode = data.get('totp', '')

    # Basic brute force protection: 5 failures per (username, IP address) => 60 seconds lock
    # The username is bounded before being used as a key, so a huge request body cannot
    # inflate the map, and PruneLoginAttempts() keeps it size-bounded.
    attemptKey = f"{username[:255].lower()}|{request.remote_addr}"
    PruneLoginAttempts()
    attempts = datetime.now()
    with LOGIN_ATTEMPTS_MUTEX:
        failures, lastAttempt, lockedUntil = LOGIN_ATTEMPTS.get(attemptKey, (0, None, None))
        remaining = 0
        if lockedUntil is not None and attempts < lockedUntil:
            remaining = max(1, int((lockedUntil - attempts).total_seconds()))
        elif lastAttempt is not None and (attempts - lastAttempt).total_seconds() >= LOGIN_ATTEMPTS_WINDOW:
            # A counter whose last attempt falls outside the window no longer counts: five
            # failures spread over hours must not lock the account (it is a window, not a total).
            failures, lockedUntil = 0, None
            LOGIN_ATTEMPTS.pop(attemptKey, None)
    if remaining:
        return ResponseObject(False, f"Too many failed attempts. Please try again in {remaining} second(s).")

    valid, message, admin = DashboardAdmins.SignIn(username, password, totpCode)
    if valid:
        with LOGIN_ATTEMPTS_MUTEX:
            LOGIN_ATTEMPTS.pop(attemptKey, None)
        # A new sign-in must never inherit state from a previous session (in particular the
        # "postpone MFA" flag): the browser could otherwise sign in as another administrator
        # and keep the exemption granted earlier.
        session.clear()
        authToken = hashlib.sha256(f"{username}{datetime.now()}{app.secret_key}".encode()).hexdigest()
        session['role'] = 'admin'
        session['username'] = authToken
        session['admin_id'] = admin.get('AdminID')
        session['admin_username'] = admin.get('Username')
        session['signInMethod'] = 'local'
        # The MFA gate is verified per session: an account that already has a verified TOTP
        # could only sign in by presenting it (or a recovery code), so this session has
        # proven the second factor. Accounts still enrolling keep False until they finish.
        session['mfa_verified'] = not bool(admin.get("MfaSetupRequired"))
        body = {
            "status": True,
            "message": DashboardConfig.GetConfig("Other", "welcome_session")[1],
            "data": None,
            # The dashboard asks the user to enrol MFA when the account has none and it is required
            "mfaSetupRequired": bool(admin.get("MfaSetupRequired"))
            and DashboardConfig.GetConfig("Server", "require_mfa")[1],
            "usedRecoveryCode": bool(admin.get("UsedRecoveryCode")),
            "recoveryCodesRemaining": int(admin.get("RecoveryCodesRemaining") or 0),
        }
        resp = Flask.make_response(app, body)
        resp.content_type = "application/json"
        resp.set_cookie("authToken", authToken)
        session.permanent = True
        if admin.get("UsedRecoveryCode"):
            DashboardLogger.log(str(request.url), str(request.remote_addr),
                                Message=f"Login with a recovery code: {username}")
        DashboardLogger.log(str(request.url), str(request.remote_addr), Message=f"Login success: {username}")
        return resp

    with LOGIN_ATTEMPTS_MUTEX:
        now = datetime.now()
        failures = LOGIN_ATTEMPTS.get(attemptKey, (0, None, None))[0]
        locked = failures + 1 >= LOGIN_ATTEMPTS_THRESHOLD
        if locked:
            LOGIN_ATTEMPTS[attemptKey] = (0, now, now + timedelta(seconds=LOGIN_ATTEMPTS_LOCK))
        else:
            LOGIN_ATTEMPTS[attemptKey] = (failures + 1, now, None)
    if locked:
        DashboardLogger.log(str(request.url), str(request.remote_addr),
                            Message=f"Login temporarily locked after {failures + 1} failures: {username}")
    DashboardLogger.log(str(request.url), str(request.remote_addr), Message=f"Login failed: {username}")
    return ResponseObject(False, message or "Sorry, your username or password is incorrect.")

@app.get(f'{APP_PREFIX}/api/signout')
def API_SignOut():
    resp = ResponseObject(True, "")
    resp.delete_cookie("authToken")
    if session.get('signInMethod') == "OIDC":
        status, oidc_config = AdminOIDC.GetProviderConfiguration(session.get('signInPayload').get("Provider"))
        signOut = requests.get(
            oidc_config.get("end_session_endpoint"),
            params={
                'id_token_hint': session.get('signInPayload').get("Payload").get('sid')
            }
        )
    session.clear()
    return resp

'''
Administrators (multi-admin management)
'''
@app.get(f'{APP_PREFIX}/api/admins')
def API_GetAdmins():
    return ResponseObject(data=DashboardAdmins.GetAllAdmins())


@app.get(f'{APP_PREFIX}/api/admins/me')
def API_GetCurrentAdmin():
    admin = DashboardAdmins.GetAdmin(session.get('admin_id'))
    if admin is None and session.get('role') == 'admin' and session.get('signInMethod') == 'local':
        # Sessions created before the multi-administrator update have no admin_id:
        # rebind them on the account of wg-dashboard.ini so the MFA screen can work.
        candidate = DashboardAdmins.GetAdminByUsername(DashboardConfig.GetConfig("Account", "username")[1])
        if candidate is not None:
            session['admin_id'] = candidate.get("AdminID")
            session['admin_username'] = candidate.get("Username")
            admin = candidate
    if admin is None:
        if session.get('role') != 'admin':
            return ResponseObject(False, "Administrator does not exist")
        # API key or OIDC session: there is no local administrator row behind it
        return ResponseObject(data={
            "AdminID": None,
            "Username": "api-key" if DashboardConfig.APIAccessed else "OIDC",
            "Email": "",
            "Enabled": 1,
            "TotpEnabled": False,
            "MfaSetupRequired": False,
            "CreatedDate": None,
            "LastLoginDate": None,
            "CreatedBy": session.get('signInMethod', 'oidc'),
        })
    payload = DashboardAdmins.Public(admin)
    payload["MfaSetupRequired"] = (not payload.get("TotpEnabled")) \
        and DashboardConfig.GetConfig("Server", "require_mfa")[1] \
        and not session.get("mfa_postponed")
    payload["MfaPostponeAllowed"] = (not payload.get("TotpEnabled")) \
        and DashboardConfig.GetConfig("Server", "require_mfa")[1] \
        and DashboardConfig.GetConfig("Server", "allow_mfa_postpone")[1] \
        and not session.get("mfa_postponed")
    # The enrolment page resumes from several places (redirect at start-up, sign-in redirect):
    # only the server knows whether the first-run password change is still pending.
    payload["WelcomeSession"] = bool(DashboardConfig.GetConfig("Other", "welcome_session")[1])
    return ResponseObject(data=payload)


def IsPendingMfaSession() -> bool:
    """True when the signed-in local administrator still owes its mandatory MFA enrolment.

    Used to keep a half-authenticated session (signed in, MFA not enrolled yet) on its own
    account: the setup routes are reachable during enrolment, so they must not become a way
    to touch another administrator's MFA or recovery codes.
    """
    if session.get('signInMethod') != 'local' or session.get('admin_id') is None:
        return False
    if not DashboardConfig.GetConfig("Server", "require_mfa")[1] or session.get('mfa_postponed'):
        return False
    try:
        admin = DashboardAdmins.GetAdmin(session.get('admin_id'))
    except Exception:
        return True  # fail closed
    if admin is None:
        return True
    return not (admin.get("TotpKey") and int(admin.get("TotpVerified") or 0) == 1)


def DenyAdminChangeWhileMfaPending(adminID: str):
    """Reject a mutation of another administrator while this session still owes its enrolment."""
    if IsPendingMfaSession() and adminID != session.get('admin_id'):
        return ResponseObject(
            False, "Multi-factor authentication setup is required before managing another administrator.")
    return None


@app.post(f'{APP_PREFIX}/api/admins/add')
def API_AddAdmin():
    data = request.get_json() or {}
    status, message = DashboardAdmins.AddAdmin(
        data.get('username', ''), data.get('email', ''),
        data.get('password', ''), data.get('confirmPassword', ''),
        session.get('admin_username') or 'administrator')
    if status:
        DashboardLogger.log(str(request.url), str(request.remote_addr),
                            Message=f"Administrator created: {data.get('username', '')}")
    return ResponseObject(status, message)


@app.post(f'{APP_PREFIX}/api/admins/update')
def API_UpdateAdmin():
    data = request.get_json() or {}
    status, message = DashboardAdmins.UpdateAdmin(
        data.get('AdminID', ''), data.get('username', ''), data.get('email', ''))
    return ResponseObject(status, message)


@app.post(f'{APP_PREFIX}/api/admins/setPassword')
def API_SetAdminPassword():
    data = request.get_json() or {}
    if data.get('AdminID', '') == session.get('admin_id'):
        # Changing your own password must go through the verified flow: otherwise a session
        # could pick a new password and then use it to pass the MFA / recovery-code checks.
        return API_SetOwnAdminPassword()
    status, message = DashboardAdmins.SetPassword(
        data.get('AdminID', ''), data.get('newPassword', ''), data.get('confirmPassword', ''))
    if status:
        DashboardLogger.log(str(request.url), str(request.remote_addr),
                            Message="Administrator password reset from the dashboard")
    return ResponseObject(status, message)


@app.post(f'{APP_PREFIX}/api/admins/me/password')
def API_SetOwnAdminPassword():
    adminID = session.get('admin_id')
    if adminID is None:
        return ResponseObject(False, "This session is not linked to a local administrator")
    data = request.get_json() or {}
    status, message = DashboardAdmins.SetPassword(
        adminID, data.get('newPassword', ''), data.get('confirmPassword', ''),
        data.get('currentPassword', ''))
    return ResponseObject(status, message)


@app.post(f'{APP_PREFIX}/api/admins/toggle')
def API_ToggleAdmin():
    data = request.get_json() or {}
    status, message = DashboardAdmins.SetEnabled(
        data.get('AdminID', ''), bool(data.get('Enabled', False)), session.get('admin_id'))
    if status:
        DashboardLogger.log(str(request.url), str(request.remote_addr),
                            Message=f"Administrator {'enabled' if data.get('Enabled') else 'disabled'}: {data.get('AdminID', '')}")
    return ResponseObject(status, message)


@app.post(f'{APP_PREFIX}/api/admins/delete')
def API_DeleteAdmin():
    data = request.get_json() or {}
    admin = DashboardAdmins.GetAdmin(data.get('AdminID', ''))
    status, message = DashboardAdmins.DeleteAdmin(data.get('AdminID', ''), session.get('admin_id'))
    if status and admin is not None:
        DashboardLogger.log(str(request.url), str(request.remote_addr),
                            Message=f"Administrator deleted: {admin.get('Username')}")
    return ResponseObject(status, message)


'''
Administrators - multi-factor authentication (TOTP)
'''
@app.post(f'{APP_PREFIX}/api/admins/totp/start')
def API_StartAdminTotp():
    data = request.get_json() or {}
    denied = DenyAdminChangeWhileMfaPending(data.get('AdminID', ''))
    if denied is not None:
        return denied
    status, message, payload = DashboardAdmins.StartTotp(data.get('AdminID', ''))
    return ResponseObject(status, message, data=payload)


@app.post(f'{APP_PREFIX}/api/admins/totp/verify')
def API_VerifyAdminTotp():
    data = request.get_json() or {}
    denied = DenyAdminChangeWhileMfaPending(data.get('AdminID', ''))
    if denied is not None:
        return denied
    admin = DashboardAdmins.GetAdmin(data.get('AdminID', ''))
    status, message = DashboardAdmins.VerifyTotp(data.get('AdminID', ''), data.get('code', ''))
    if status and admin is not None:
        if admin.get("AdminID") == session.get('admin_id'):
            # The enrolment of this very session is complete: its second factor is proven
            session['mfa_verified'] = True
        DashboardLogger.log(str(request.url), str(request.remote_addr),
                            Message=f"MFA enabled for administrator: {admin.get('Username')}")
    return ResponseObject(status, message)


@app.post(f'{APP_PREFIX}/api/admins/totp/disable')
def API_DisableAdminTotp():
    data = request.get_json() or {}
    adminID = data.get('AdminID', '')
    admin = DashboardAdmins.GetAdmin(adminID)
    if admin is None:
        return ResponseObject(False, "Administrator does not exist")
    # Disabling the MFA of your own account requires your current password
    if adminID == session.get('admin_id'):
        if not DashboardAdmins.CheckPassword(adminID, data.get('currentPassword', '')):
            return ResponseObject(False, "Current password does not match")
    status, message = DashboardAdmins.DisableTotp(adminID)
    if status:
        DashboardLogger.log(str(request.url), str(request.remote_addr),
                            Message=f"MFA disabled for administrator: {admin.get('Username')}")
        # With a mandatory MFA, an administrator who removes his own MFA can no longer use the
        # dashboard: sign the session out instead of bouncing him back to the enrolment page.
        signedOut = False
        if adminID == session.get('admin_id') and DashboardConfig.GetConfig("Server", "require_mfa")[1]:
            session.clear()
            signedOut = True
        return ResponseObject(True, None, data={"SignedOut": signedOut})
    return ResponseObject(False, message)


@app.get(f'{APP_PREFIX}/api/admins/totp/required')
def API_IsAdminMfaRequired():
    """Tell the sign in page whether the OTP field must be displayed for this username.

    The answer must not depend on the account: a per-account answer would let an
    unauthenticated caller enumerate the administrators, and single out the ones without
    MFA (any answer different from "account with MFA" identifies an existing password-only
    account). The field is therefore offered for any non-empty username; the server only
    *requires* the code when the account has a verified TOTP (see DashboardAdmins.SignIn),
    so leaving it empty stays valid for the accounts that do not use MFA.
    """
    username = (request.args.get('username') or '').strip()
    return ResponseObject(True, data={"MfaRequired": len(username) > 0})


@app.post(f'{APP_PREFIX}/api/admins/totp/postpone')
def API_PostponeAdminMfa():
    """Skip the mandatory MFA enrolment for the current session only."""
    if not DashboardConfig.GetConfig("Server", "require_mfa")[1]:
        return ResponseObject(False, "MFA is not required")
    if not DashboardConfig.GetConfig("Server", "allow_mfa_postpone")[1]:
        return ResponseObject(False, "Postponing the MFA setup is not allowed")
    adminID = session.get('admin_id')
    admin = DashboardAdmins.GetAdmin(adminID)
    if admin is None:
        return ResponseObject(False, "This session is not linked to a local administrator")
    if admin.get("TotpKey") and int(admin.get("TotpVerified") or 0) == 1:
        return ResponseObject(False, "MFA is already enabled for this administrator")
    session['mfa_postponed'] = True
    DashboardLogger.log(str(request.url), str(request.remote_addr),
                        Message=f"MFA setup postponed for administrator: {admin.get('Username')}")
    return ResponseObject(True)


@app.post(f'{APP_PREFIX}/api/admins/totp/recoveryCodes')
def API_GenerateAdminRecoveryCodes():
    data = request.get_json() or {}
    adminID = data.get('AdminID', '')
    denied = DenyAdminChangeWhileMfaPending(adminID)
    if denied is not None:
        return denied
    admin = DashboardAdmins.GetAdmin(adminID)
    if admin is None:
        return ResponseObject(False, "Administrator does not exist")
    if adminID == session.get('admin_id'):
        # First generation (right after the MFA setup) does not need the password,
        # regenerating or revoking codes does.
        if DashboardAdmins.HasAnyRecoveryCodes(adminID):
            if not DashboardAdmins.CheckPassword(adminID, data.get('currentPassword', '')):
                return ResponseObject(False, "Current password does not match")
    status, message, codes = DashboardAdmins.GenerateRecoveryCodes(adminID)
    if status:
        DashboardLogger.log(str(request.url), str(request.remote_addr),
                            Message=f"Recovery codes regenerated for administrator: {admin.get('Username')}")
        return ResponseObject(True, None, data={
            "Codes": codes,
            "Remaining": len(codes),
        })
    return ResponseObject(False, message)


@app.post(f'{APP_PREFIX}/api/admins/totp/recoveryCodes/revoke')
def API_RevokeAdminRecoveryCodes():
    data = request.get_json() or {}
    adminID = data.get('AdminID', '')
    denied = DenyAdminChangeWhileMfaPending(adminID)
    if denied is not None:
        return denied
    admin = DashboardAdmins.GetAdmin(adminID)
    if admin is None:
        return ResponseObject(False, "Administrator does not exist")
    if adminID == session.get('admin_id'):
        if not DashboardAdmins.CheckPassword(adminID, data.get('currentPassword', '')):
            return ResponseObject(False, "Current password does not match")
    status, message = DashboardAdmins.RevokeRecoveryCodes(adminID)
    if status:
        DashboardLogger.log(str(request.url), str(request.remote_addr),
                            Message=f"Recovery codes revoked for administrator: {admin.get('Username')}")
    return ResponseObject(status, message)


@app.get(f'{APP_PREFIX}/api/getWireguardConfigurations')
def API_getWireguardConfigurations():
    InitWireguardConfigurationsList()
    return ResponseObject(data=[wc for wc in WireguardConfigurations.values()])

@app.get(f'{APP_PREFIX}/api/newConfigurationTemplates')
def API_NewConfigurationTemplates():
    return ResponseObject(data=NewConfigurationTemplates.GetTemplates())

@app.get(f'{APP_PREFIX}/api/newConfigurationTemplates/createTemplate')
def API_NewConfigurationTemplates_CreateTemplate():
    return ResponseObject(data=NewConfigurationTemplates.CreateTemplate().model_dump())

@app.post(f'{APP_PREFIX}/api/newConfigurationTemplates/updateTemplate')
def API_NewConfigurationTemplates_UpdateTemplate():
    data = request.get_json()
    template = data.get('Template', None)
    if not template:
        return ResponseObject(False, "Please provide template")
    
    status, msg = NewConfigurationTemplates.UpdateTemplate(template)
    return ResponseObject(status, msg)

@app.post(f'{APP_PREFIX}/api/newConfigurationTemplates/deleteTemplate')
def API_NewConfigurationTemplates_DeleteTemplate():
    data = request.get_json()
    template = data.get('Template', None)
    if not template:
        return ResponseObject(False, "Please provide template")

    status, msg = NewConfigurationTemplates.DeleteTemplate(template)
    return ResponseObject(status, msg)

@app.post(f'{APP_PREFIX}/api/addWireguardConfiguration')
def API_addWireguardConfiguration():
    data = request.get_json()
    requiredKeys = [
        "ConfigurationName", "Address", "ListenPort", "PrivateKey", "Protocol"
    ]
    for i in requiredKeys:
        if i not in data.keys():
            return ResponseObject(False, "Please provide all required parameters.")
    
    if data.get("Protocol") not in ProtocolsEnabled():
        return ResponseObject(False, "Please provide a valid protocol: wg / awg.")

    # The name becomes a file name and an interface name passed to wg / wg-quick
    name = data['ConfigurationName']
    if not isinstance(name, str) or name in ['.', '..'] or not re.fullmatch(r'[a-zA-Z0-9_=+.\-]{1,15}', name):
        return ResponseObject(False, "Configuration name is either too long or contains an illegal character",
                              "ConfigurationName")

    # Check duplicate names, ports, address
    for i in WireguardConfigurations.values():
        if i.Name == data['ConfigurationName']:
            return ResponseObject(False,
                                  f"Already have a configuration with the name \"{data['ConfigurationName']}\"",
                                  "ConfigurationName")

        if str(i.ListenPort) == str(data["ListenPort"]):
            return ResponseObject(False,
                                  f"Already have a configuration with the port \"{data['ListenPort']}\"",
                                  "ListenPort")

        if i.Address == data["Address"]:
            return ResponseObject(False,
                                  f"Already have a configuration with the address \"{data['Address']}\"",
                                  "Address")

    if "Backup" in data.keys():
        path = {
            "wg": DashboardConfig.GetConfig("Server", "wg_conf_path")[1],
            "awg": DashboardConfig.GetConfig("Server", "awg_conf_path")[1]
        }
     
        if (os.path.exists(os.path.join(path['wg'], 'WGDashboard_Backup', data["Backup"])) and
                os.path.exists(os.path.join(path['wg'], 'WGDashboard_Backup', data["Backup"].replace('.conf', '.sql')))):
            protocol = "wg"
        elif (os.path.exists(os.path.join(path['awg'], 'WGDashboard_Backup', data["Backup"])) and
              os.path.exists(os.path.join(path['awg'], 'WGDashboard_Backup', data["Backup"].replace('.conf', '.sql')))):
            protocol = "awg"
        else:
            return ResponseObject(False, "Backup does not exist")
        
        shutil.copy(
            os.path.join(path[protocol], 'WGDashboard_Backup', data["Backup"]),
            os.path.join(path[protocol], f'{data["ConfigurationName"]}.conf')
        )
        WireguardConfigurations[data['ConfigurationName']] = (
            WireguardConfiguration(DashboardConfig, AllPeerJobs, AllPeerShareLinks, DashboardWebHooks, data=data, name=data['ConfigurationName'])) if protocol == 'wg' else (
            AmneziaConfiguration(DashboardConfig, AllPeerJobs, AllPeerShareLinks, DashboardWebHooks, data=data, name=data['ConfigurationName']))
    else:
        WireguardConfigurations[data['ConfigurationName']] = (
            WireguardConfiguration(DashboardConfig, AllPeerJobs, AllPeerShareLinks, DashboardWebHooks, data=data)) if data.get('Protocol') == 'wg' else (
            AmneziaConfiguration(DashboardConfig, AllPeerJobs, AllPeerShareLinks, DashboardWebHooks, data=data))
    return ResponseObject()

@app.get(f'{APP_PREFIX}/api/toggleWireguardConfiguration')
def API_toggleWireguardConfiguration():
    configurationName = request.args.get('configurationName')
    if configurationName is None or len(
            configurationName) == 0 or configurationName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Please provide a valid configuration name", status_code=404)
    toggleStatus, msg = WireguardConfigurations[configurationName].toggleConfiguration()
    return ResponseObject(toggleStatus, msg, WireguardConfigurations[configurationName].Status)

@app.post(f'{APP_PREFIX}/api/updateWireguardConfiguration')
def API_updateWireguardConfiguration():
    data = request.get_json()
    requiredKeys = ["Name"]
    for i in requiredKeys:
        if i not in data.keys():
            return ResponseObject(False, "Please provide these following field: " + ", ".join(requiredKeys))
    name = data.get("Name")
    if name not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist", status_code=404)
    
    status, msg = WireguardConfigurations[name].updateConfigurationSettings(data)
    
    return ResponseObject(status, message=msg, data=WireguardConfigurations[name])

@app.post(f'{APP_PREFIX}/api/updateWireguardConfigurationInfo')
def API_updateWireguardConfigurationInfo():
    data = request.get_json()
    name = data.get('Name')
    key = data.get('Key')
    value = data.get('Value')
    if not all([data, key, name]):
        return ResponseObject(status=False, message="Please provide configuration name, key and value")
    if name not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist", status_code=404)
    
    status, msg, key = WireguardConfigurations[name].updateConfigurationInfo(key, value)
    
    return ResponseObject(status=status, message=msg, data=key)

@app.get(f'{APP_PREFIX}/api/getWireguardConfigurationRawFile')
def API_GetWireguardConfigurationRawFile():
    configurationName = request.args.get('configurationName')
    if configurationName is None or len(
            configurationName) == 0 or configurationName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Please provide a valid configuration name", status_code=404)
    
    return ResponseObject(data={
        "path": WireguardConfigurations[configurationName].configPath,
        "content": WireguardConfigurations[configurationName].getRawConfigurationFile()
    })

@app.post(f'{APP_PREFIX}/api/updateWireguardConfigurationRawFile')
def API_UpdateWireguardConfigurationRawFile():
    data = request.get_json()
    configurationName = data.get('configurationName')
    rawConfiguration = data.get('rawConfiguration')
    if configurationName is None or len(
            configurationName) == 0 or configurationName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Please provide a valid configuration name")
    if rawConfiguration is None or len(rawConfiguration) == 0:
        return ResponseObject(False, "Please provide content")
    
    status, err = WireguardConfigurations[configurationName].updateRawConfigurationFile(rawConfiguration)

    return ResponseObject(status=status, message=err)

@app.post(f'{APP_PREFIX}/api/deleteWireguardConfiguration')
def API_deleteWireguardConfiguration():
    data = request.get_json()
    if "ConfigurationName" not in data.keys() or data.get("ConfigurationName") is None or data.get("ConfigurationName") not in WireguardConfigurations.keys():
        return ResponseObject(False, "Please provide the configuration name you want to delete", status_code=404)
    rp =  WireguardConfigurations.pop(data.get("ConfigurationName"))
    
    status = rp.deleteConfiguration()
    if not status:
        WireguardConfigurations[data.get("ConfigurationName")] = rp
    return ResponseObject(status)

@app.post(f'{APP_PREFIX}/api/renameWireguardConfiguration')
def API_renameWireguardConfiguration():
    data = request.get_json()
    keys = ["ConfigurationName", "NewConfigurationName"]
    for k in keys:
        if (k not in data.keys() or data.get(k) is None or len(data.get(k)) == 0 or 
                (k == "ConfigurationName" and data.get(k) not in WireguardConfigurations.keys())): 
            return ResponseObject(False, "Please provide the configuration name you want to rename", status_code=404)
    
    if data.get("NewConfigurationName") in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration name already exist", status_code=400)
    
    rc = WireguardConfigurations.pop(data.get("ConfigurationName"))
    
    status, message = rc.renameConfiguration(data.get("NewConfigurationName"))
    if status:
        WireguardConfigurations[data.get("NewConfigurationName")] = (WireguardConfiguration(DashboardConfig, AllPeerJobs, AllPeerShareLinks, DashboardWebHooks, data.get("NewConfigurationName")) if rc.Protocol == 'wg' else AmneziaConfiguration(DashboardConfig, AllPeerJobs, AllPeerShareLinks, DashboardWebHooks, data.get("NewConfigurationName")))
    else:
        WireguardConfigurations[data.get("ConfigurationName")] = rc
    return ResponseObject(status, message)

@app.get(f'{APP_PREFIX}/api/getWireguardConfigurationRealtimeTraffic')
def API_getWireguardConfigurationRealtimeTraffic():
    configurationName = request.args.get('configurationName')
    if configurationName is None or configurationName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist", status_code=404)
    return ResponseObject(data=WireguardConfigurations[configurationName].getRealtimeTrafficUsage())

@app.get(f'{APP_PREFIX}/api/getWireguardConfigurationBackup')
def API_getWireguardConfigurationBackup():
    configurationName = request.args.get('configurationName')
    if configurationName is None or configurationName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist",  status_code=404)
    return ResponseObject(data=WireguardConfigurations[configurationName].getBackups())

@app.get(f'{APP_PREFIX}/api/getAllWireguardConfigurationBackup')
def API_getAllWireguardConfigurationBackup():
    data = {
        "ExistingConfigurations": {},
        "NonExistingConfigurations": {}
    }
    existingConfiguration = WireguardConfigurations.keys()
    for i in existingConfiguration:
        b = WireguardConfigurations[i].getBackups(True)
        if len(b) > 0:
            data['ExistingConfigurations'][i] = WireguardConfigurations[i].getBackups(True)
            
    for protocol in ProtocolsEnabled():
        directory = os.path.join(DashboardConfig.GetConfig("Server", f"{protocol}_conf_path")[1], 'WGDashboard_Backup')
        if os.path.exists(directory):
            files = [(file, os.path.getctime(os.path.join(directory, file)))
                     for file in os.listdir(directory) if os.path.isfile(os.path.join(directory, file))]
            files.sort(key=lambda x: x[1], reverse=True)
        
            for f, ct in files:
                if RegexMatch(r"^(.+)_(\d+)\.(conf)$", f):
                    s = re.search(r"^(.+)_(\d+)\.(conf)$", f)
                    name = s.group(1)
                    if name not in existingConfiguration:
                        if name not in data['NonExistingConfigurations'].keys():
                            data['NonExistingConfigurations'][name] = []
                        
                        date = s.group(2)
                        d = {
                            "protocol": protocol,
                            "filename": f,
                            "backupDate": date,
                            "content": open(os.path.join(DashboardConfig.GetConfig("Server", f"{protocol}_conf_path")[1], 'WGDashboard_Backup', f), 'r').read()
                        }
                        if f.replace(".conf", ".sql") in list(os.listdir(directory)):
                            d['database'] = True
                            d['databaseContent'] = open(os.path.join(DashboardConfig.GetConfig("Server", f"{protocol}_conf_path")[1], 'WGDashboard_Backup', f.replace(".conf", ".sql")), 'r').read()
                        data['NonExistingConfigurations'][name].append(d)
    return ResponseObject(data=data)

@app.get(f'{APP_PREFIX}/api/createWireguardConfigurationBackup')
def API_createWireguardConfigurationBackup():
    configurationName = request.args.get('configurationName')
    if configurationName is None or configurationName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist",  status_code=404)
    return ResponseObject(status=WireguardConfigurations[configurationName].backupConfigurationFile()[0], 
                          data=WireguardConfigurations[configurationName].getBackups())

@app.post(f'{APP_PREFIX}/api/deleteWireguardConfigurationBackup')
def API_deleteWireguardConfigurationBackup():
    data = request.get_json()
    if ("ConfigurationName" not in data.keys() or 
            "BackupFileName" not in data.keys() or
            len(data['ConfigurationName']) == 0 or 
            len(data['BackupFileName']) == 0):
        return ResponseObject(False, 
        "Please provide configurationName and backupFileName in body",  status_code=400)
    configurationName = data['ConfigurationName']
    backupFileName = data['BackupFileName']
    if configurationName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist", status_code=404)
    
    status = WireguardConfigurations[configurationName].deleteBackup(backupFileName)
    return ResponseObject(status=status, message=(None if status else 'Backup file does not exist'), 
                          status_code = (200 if status else 404))

@app.get(f'{APP_PREFIX}/api/downloadWireguardConfigurationBackup')
def API_downloadWireguardConfigurationBackup():
    configurationName = os.path.basename(request.args.get('configurationName'))
    backupFileName = os.path.basename(request.args.get('backupFileName'))

    if configurationName is None or configurationName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist", status_code=404)

    status, zip = WireguardConfigurations[configurationName].downloadBackup(backupFileName)

    if not status:
        current_app.logger.error(f"Failed to download a requested backup.\nConfiguration Name: {configurationName}\nBackup File Name: {backupFileName}")
        return ResponseObject(False, "Internal server error", status_code=500)

    return send_file(os.path.join('download', zip), as_attachment=True)

@app.post(f'{APP_PREFIX}/api/restoreWireguardConfigurationBackup')
def API_restoreWireguardConfigurationBackup():
    data = request.get_json()
    if ("ConfigurationName" not in data.keys() or
            "BackupFileName" not in data.keys() or
            len(data['ConfigurationName']) == 0 or
            len(data['BackupFileName']) == 0):
        return ResponseObject(False,
                              "Please provide ConfigurationName and BackupFileName in body", status_code=400)
    configurationName = data['ConfigurationName']
    backupFileName = data['BackupFileName']
    if configurationName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist", status_code=404)
    
    status = WireguardConfigurations[configurationName].restoreBackup(backupFileName)
    return ResponseObject(status=status, message=(None if status else 'Restore backup failed'))
    
@app.get(f'{APP_PREFIX}/api/getDashboardConfiguration')
def API_getDashboardConfiguration():
    return ResponseObject(data=DashboardConfig.toJson())

@app.post(f'{APP_PREFIX}/api/updateDashboardConfigurationItem')
def API_updateDashboardConfigurationItem():
    data = request.get_json()
    if "section" not in data.keys() or "key" not in data.keys() or "value" not in data.keys():
        return ResponseObject(False, "Invalid request.")
    if data['section'] == "Account" and data['key'] == "username":
        # Validate the conflict *before* the ini is written: a rejected rename would otherwise
        # leave the ini and the administrator table out of sync.
        newUsername = data['value'].get('username') if isinstance(data['value'], dict) else data['value']
        newUsername = str(newUsername or "").strip()
        existing = DashboardAdmins.GetAdminByUsername(newUsername) if newUsername else None
        if existing is not None and existing.get("CreatedBy") != "wg-dashboard.ini":
            return ResponseObject(False, "This username is already used by another administrator.")
    if (data['section'] == "Account" and data['key'] in ("enable_totp", "totp_verified")
            and str(data['value']).strip().lower() in ("false", "0", "")):
        # The legacy MFA controls were removed from the interface, and this write would clear the
        # TOTP secret *and* the recovery codes without asking for the current password (unlike
        # /api/admins/totp/disable). Per-account MFA is now the only supported path.
        return ResponseObject(
            False, "The legacy MFA reset has been removed. Use Settings -> Administrators, "
                   "which requires your current password.")
    valid, msg = DashboardConfig.SetConfig(
        data["section"], data["key"], data['value'])
    if not valid:
        return ResponseObject(False, msg)
    if data['section'] == "Account" and data['key'] == "password":
        DashboardAdmins.SyncPasswordFromConfig(data['value'].get('newPassword', ''))
    if data['section'] == "Account" and data['key'] == "username":
        # Sign in reads the administrator table: renaming the ini account must rename the
        # mirrored administrator too, otherwise the old login stays valid and the new one
        # is unusable (and later password synchronisations look up the wrong account).
        DashboardAdmins.RenameFromConfig()
    if data['section'] == "Server":
        if data['key'] == 'wg_conf_path':
            WireguardConfigurations.clear()
            WireguardConfigurations.clear()
            InitWireguardConfigurationsList()
    return ResponseObject(True, data=DashboardConfig.GetConfig(data["section"], data["key"])[1])

@app.get(f'{APP_PREFIX}/api/getDashboardAPIKeys')
def API_getDashboardAPIKeys():
    if DashboardConfig.GetConfig('Server', 'dashboard_api_key'):
        return ResponseObject(data=DashboardConfig.DashboardAPIKeys)
    return ResponseObject(False, "WGDashboard API Keys function is disabled")

@app.post(f'{APP_PREFIX}/api/newDashboardAPIKey')
def API_newDashboardAPIKey():
    data = request.get_json()
    if DashboardConfig.GetConfig('Server', 'dashboard_api_key'):
        try:
            if data['NeverExpire']:
                expiredAt = None
            else:
                expiredAt = datetime.strptime(data['ExpiredAt'], '%Y-%m-%d %H:%M:%S')
            DashboardConfig.createAPIKeys(expiredAt)
            return ResponseObject(True, data=DashboardConfig.DashboardAPIKeys)
        except Exception as e:
            return ResponseObject(False, str(e))
    return ResponseObject(False, "Dashboard API Keys function is disbaled")

@app.post(f'{APP_PREFIX}/api/deleteDashboardAPIKey')
def API_deleteDashboardAPIKey():
    data = request.get_json()
    if DashboardConfig.GetConfig('Server', 'dashboard_api_key'):
        if len(data['Key']) > 0 and len(list(filter(lambda x : x.Key == data['Key'], DashboardConfig.DashboardAPIKeys))) > 0:
            DashboardConfig.deleteAPIKey(data['Key'])
            return ResponseObject(True, data=DashboardConfig.DashboardAPIKeys)
        else:
            return ResponseObject(False, "API Key does not exist", status_code=404)
    return ResponseObject(False, "Dashboard API Keys function is disbaled")
    
@app.post(f'{APP_PREFIX}/api/updatePeerSettings/<configName>')
def API_updatePeerSettings(configName):
    data = request.get_json()
    id = data['id']
    if len(id) > 0 and configName in WireguardConfigurations.keys():
        name = data['name']
        private_key = data['private_key']
        dns_addresses = data['DNS']
        allowed_ip = data['allowed_ip']
        endpoint_allowed_ip = data['endpoint_allowed_ip']
        preshared_key = data['preshared_key']
        mtu = data['mtu']
        keepalive = data['keepalive']
        notes = data.get('notes', '')
        wireguardConfig = WireguardConfigurations[configName]
        foundPeer, peer = wireguardConfig.searchPeer(id)
        if foundPeer:
            if wireguardConfig.Protocol == 'wg':
                status, msg = peer.updatePeer(name,
                                              private_key,
                                              preshared_key, 
                                              dns_addresses,
                                              allowed_ip,
                                              endpoint_allowed_ip,
                                              mtu,
                                              keepalive,
                                              notes)
            else:
                status, msg = peer.updatePeer(name,
                                              private_key,
                                              preshared_key,
                                              dns_addresses,
                                              allowed_ip,
                                              endpoint_allowed_ip,
                                              mtu,
                                              keepalive,
                                              notes)
            wireguardConfig.getPeers()
            DashboardWebHooks.RunWebHook('peer_updated', {
                "configuration": wireguardConfig.Name,
                "peers": [id]
            })
            return ResponseObject(status, msg)
            
    return ResponseObject(False, "Peer does not exist")

@app.post(f'{APP_PREFIX}/api/resetPeerData/<configName>')
def API_resetPeerData(configName):
    data = request.get_json()
    id = data['id']
    type = data['type']
    if len(id) == 0 or configName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration/Peer does not exist")
    wgc = WireguardConfigurations.get(configName)
    foundPeer, peer = wgc.searchPeer(id)
    if not foundPeer:
        return ResponseObject(False, "Configuration/Peer does not exist")
    
    resetStatus = peer.resetDataUsage(type)
    if resetStatus:
        wgc.restrictPeers([id])
        wgc.allowAccessPeers([id])
    
    return ResponseObject(status=resetStatus)

@app.post(f'{APP_PREFIX}/api/deletePeers/<configName>')
def API_deletePeers(configName: str) -> ResponseObject:
    data = request.get_json()
    peers = data['peers']
    if configName in WireguardConfigurations.keys():
        if len(peers) == 0:
            return ResponseObject(False, "Please specify one or more peers", status_code=400)
        configuration = WireguardConfigurations.get(configName)
        status, msg = configuration.deletePeers(peers, AllPeerJobs, AllPeerShareLinks)
        
        # Delete Assignment
        
        for p in peers:
            assignments = DashboardClients.DashboardClientsPeerAssignment.GetAssignedClients(configName, p)
            for c in assignments:
                DashboardClients.DashboardClientsPeerAssignment.UnassignClients(c.AssignmentID)
        
        return ResponseObject(status, msg)

    return ResponseObject(False, "Configuration does not exist", status_code=404)

@app.post(f'{APP_PREFIX}/api/restrictPeers/<configName>')
def API_restrictPeers(configName: str) -> ResponseObject:
    data = request.get_json()
    peers = data['peers']
    if configName in WireguardConfigurations.keys():
        if len(peers) == 0:
            return ResponseObject(False, "Please specify one or more peers")
        configuration = WireguardConfigurations.get(configName)
        status, msg = configuration.restrictPeers(peers)
        return ResponseObject(status, msg)
    return ResponseObject(False, "Configuration does not exist", status_code=404)

@app.post(f'{APP_PREFIX}/api/sharePeer/create')
def API_sharePeer_create():
    data: dict[str, str] = request.get_json()
    Configuration = data.get('Configuration')
    Peer = data.get('Peer')
    ExpireDate = data.get('ExpireDate')
    if Configuration is None or Peer is None:
        return ResponseObject(False, "Please specify configuration and peers")
    activeLink = AllPeerShareLinks.getLink(Configuration, Peer)
    if len(activeLink) > 0:
        return ResponseObject(True, 
                              "This peer is already sharing. Please view data for shared link.",
                                data=activeLink[0]
        )
    status, message = AllPeerShareLinks.addLink(Configuration, Peer, datetime.strptime(ExpireDate, "%Y-%m-%d %H:%M:%S"))
    if not status:
        return ResponseObject(status, message)
    return ResponseObject(data=AllPeerShareLinks.getLinkByID(message))

@app.post(f'{APP_PREFIX}/api/sharePeer/update')
def API_sharePeer_update():
    data: dict[str, str] = request.get_json()
    ShareID: str = data.get("ShareID")
    ExpireDate: str = data.get("ExpireDate")
    
    if not all([ShareID, ExpireDate]):
        return ResponseObject(False, "Please specify ShareID")
    
    if len(AllPeerShareLinks.getLinkByID(ShareID)) == 0:
        return ResponseObject(False, "ShareID does not exist")
    
    status, message = AllPeerShareLinks.updateLinkExpireDate(ShareID, datetime.strptime(ExpireDate, "%Y-%m-%d %H:%M:%S"))
    if not status:
        return ResponseObject(status, message)
    return ResponseObject(data=AllPeerShareLinks.getLinkByID(ShareID))

@app.get(f'{APP_PREFIX}/api/sharePeer/get')
def API_sharePeer_get():
    data = request.args
    ShareID = data.get("ShareID")
    if ShareID is None or len(ShareID) == 0:
        return ResponseObject(False, "Please provide ShareID")
    link = AllPeerShareLinks.getLinkByID(ShareID)
    if len(link) == 0:
        return ResponseObject(False, "This link is either expired to invalid")
    l = link[0]
    if l.Configuration not in WireguardConfigurations.keys():
        return ResponseObject(False, "The peer you're looking for does not exist")
    c = WireguardConfigurations.get(l.Configuration)
    fp, p = c.searchPeer(l.Peer)
    if not fp:
        return ResponseObject(False, "The peer you're looking for does not exist")
    
    return ResponseObject(data=p.downloadPeer())
    
@app.post(f'{APP_PREFIX}/api/allowAccessPeers/<configName>')
def API_allowAccessPeers(configName: str) -> ResponseObject:
    data = request.get_json()
    peers = data['peers']
    if configName in WireguardConfigurations.keys():
        if len(peers) == 0:
            return ResponseObject(False, "Please specify one or more peers")
        configuration = WireguardConfigurations.get(configName)
        status, msg = configuration.allowAccessPeers(peers)
        return ResponseObject(status, msg)
    return ResponseObject(False, "Configuration does not exist")

@app.post(f'{APP_PREFIX}/api/addPeers/<configName>')
def API_addPeers(configName):
    if configName in WireguardConfigurations.keys():
        data: dict = request.get_json()
        try:
            

            bulkAdd: bool = data.get("bulkAdd", False)
            bulkAddAmount: int = data.get('bulkAddAmount', 0)
            preshared_key_bulkAdd: bool = data.get('preshared_key_bulkAdd', False)

            public_key: str = data.get('public_key', "")
            allowed_ips: list[str] = data.get('allowed_ips', [])
            allowed_ips_validation: bool = data.get('allowed_ips_validation', True)
            
            config = WireguardConfigurations.get(configName)
            overridePeerSettings = config.configurationInfo.OverridePeerSettings
            
            endpoint_allowed_ip: str = data.get('endpoint_allowed_ip', (
                overridePeerSettings.EndpointAllowedIPs
                    if overridePeerSettings.EndpointAllowedIPs else DashboardConfig.GetConfig("Peers", "peer_endpoint_allowed_ip")[1]
            ))
            dns_addresses: str = data.get('DNS', (
                overridePeerSettings.DNS
                    if overridePeerSettings.DNS else DashboardConfig.GetConfig("Peers", "peer_global_DNS")[1]
            ))
            
            
            mtu: int = data.get('mtu', None)
            keep_alive: int = data.get('keepalive', None)
            notes: str = data.get('notes', '')
            preshared_key: str = data.get('preshared_key', "")            
    
            if type(mtu) is not int or mtu < 0 or mtu > 1460:
                default: str = (
                    str(overridePeerSettings.MTU)
                        if overridePeerSettings.MTU else DashboardConfig.GetConfig("Peers", "peer_mtu")[1]
                )
                if default.isnumeric():
                    try:
                        mtu = int(default)
                    except Exception as e:
                        mtu = 0
                else:
                    mtu = 0
            if type(keep_alive) is not int or keep_alive < 0:
                default = (
                    str(overridePeerSettings.PersistentKeepalive)
                        if overridePeerSettings.PersistentKeepalive else DashboardConfig.GetConfig("Peers", "peer_keep_alive")[1]
                )
                if default.isnumeric():
                    try:
                        keep_alive = int(default)
                    except Exception as e:
                        keep_alive = 0
                else:
                    keep_alive = 0
            
            if not config.getStatus():
                config.toggleConfiguration()
            ipStatus, availableIps = config.getAvailableIP(-1)
            ipCountStatus, numberOfAvailableIPs = config.getNumberOfAvailableIP()
            defaultIPSubnet = list(availableIps.keys())[0]
            if bulkAdd:
                if type(preshared_key_bulkAdd) is not bool:
                    preshared_key_bulkAdd = False
                if type(bulkAddAmount) is not int or bulkAddAmount < 1:
                    return ResponseObject(False, "Please specify amount of peers you want to add")
                if not ipStatus:
                    return ResponseObject(False, "No more available IP can assign")
                if len(availableIps.keys()) == 0:
                    return ResponseObject(False, "This configuration does not have any IP address available")
                if bulkAddAmount > sum(list(numberOfAvailableIPs.values())):
                    return ResponseObject(False,
                            f"The maximum number of peers can add is {sum(list(numberOfAvailableIPs.values()))}")
                keyPairs = []
                addedCount = 0
                for subnet in availableIps.keys():
                    for ip in availableIps[subnet]:
                        newPrivateKey = GenerateWireguardPrivateKey()[1]
                        addedCount += 1
                        keyPairs.append({
                            "private_key": newPrivateKey,
                            "id": GenerateWireguardPublicKey(newPrivateKey)[1],
                            "preshared_key": (GenerateWireguardPrivateKey()[1] if preshared_key_bulkAdd else ""),
                            "allowed_ip": ip,
                            "name": f"BulkPeer_{(addedCount + 1)}_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
                            "DNS": dns_addresses,
                            "endpoint_allowed_ip": endpoint_allowed_ip,
                            "mtu": mtu,
                            "keepalive": keep_alive,
                            "notes": ""
                        })
                        if addedCount == bulkAddAmount:
                            break
                    if addedCount == bulkAddAmount:
                        break
                if len(keyPairs) == 0 or (bulkAdd and len(keyPairs) != bulkAddAmount):
                    return ResponseObject(False, "Generating key pairs by bulk failed")
                status, addedPeers, message = config.addPeers(keyPairs)
                return ResponseObject(status=status, message=message, data=addedPeers)
    
            else:
                if config.searchPeer(public_key)[0] is True:
                    return ResponseObject(False, f"This peer already exist")
                name = data.get("name", "")
                private_key = data.get("private_key", "")

                if len(public_key) == 0:
                    if len(private_key) == 0:
                        private_key = GenerateWireguardPrivateKey()[1]
                        public_key = GenerateWireguardPublicKey(private_key)[1]
                    else:
                        public_key = GenerateWireguardPublicKey(private_key)[1]
                else:
                    if len(private_key) > 0:
                        genPub = GenerateWireguardPublicKey(private_key)[1]
                        # Check if provided pubkey match provided private key
                        if public_key != genPub:
                            return ResponseObject(False, "Provided Public Key does not match provided Private Key")
                if len(allowed_ips) == 0:
                    if ipStatus:
                        for subnet in availableIps.keys():
                            for ip in availableIps[subnet]:
                                allowed_ips.append(ip)
                                break
                    else:
                        return ResponseObject(False, "No more available IP can assign") 

                if allowed_ips_validation:
                    for i in allowed_ips:
                        found = False
                        for subnet in availableIps.keys():
                            try:
                                network = ipaddress.ip_network(subnet, False)
                                ap = ipaddress.ip_network(i)
                            except ValueError as e:
                                return ResponseObject(False, str(e))
                            if network.version == ap.version and ap.subnet_of(network):
                                found = True
                        
                        if not found:
                            return ResponseObject(False, f"This IP is not available: {i}")

                status, addedPeers, message = config.addPeers([
                    {
                        "name": name,
                        "id": public_key,
                        "private_key": private_key,
                        "allowed_ip": ','.join(allowed_ips),
                        "preshared_key": preshared_key,
                        "endpoint_allowed_ip": endpoint_allowed_ip,
                        "DNS": dns_addresses,
                        "mtu": mtu,
                        "keepalive": keep_alive,
                        "notes": notes
                    }]
                )
                return ResponseObject(status=status, message=message, data=addedPeers)
        except Exception as e:
            app.logger.error("Add peers failed", e)
            return ResponseObject(False, f"Add peers failed.")

    return ResponseObject(False, "Configuration does not exist")

@app.get(f"{APP_PREFIX}/api/downloadPeer/<configName>")
def API_downloadPeer(configName):
    data = request.args
    if configName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist")
    configuration = WireguardConfigurations[configName]
    peerFound, peer = configuration.searchPeer(data['id'])
    if len(data['id']) == 0 or not peerFound:
        return ResponseObject(False, "Peer does not exist")
    return ResponseObject(data=peer.downloadPeer())

@app.get(f"{APP_PREFIX}/api/downloadAllPeers/<configName>")
def API_downloadAllPeers(configName):
    if configName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist")
    configuration = WireguardConfigurations[configName]
    peerData = []
    untitledPeer = 0
    for i in configuration.Peers:
        file = i.downloadPeer()
        if file["fileName"] == "UntitledPeer":
            file["fileName"] = str(untitledPeer) + "_" + file["fileName"]
            untitledPeer += 1
        peerData.append(file)
    return ResponseObject(data=peerData)

@app.get(f"{APP_PREFIX}/api/getAvailableIPs/<configName>")
def API_getAvailableIPs(configName):
    if configName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist")
    status, ips = WireguardConfigurations.get(configName).getAvailableIP()
    return ResponseObject(status=status, data=ips)

@app.get(f"{APP_PREFIX}/api/getNumberOfAvailableIPs/<configName>")
def API_getNumberOfAvailableIPs(configName):
    if configName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist")
    status, ips = WireguardConfigurations.get(configName).getNumberOfAvailableIP()
    return ResponseObject(status=status, data=ips)

@app.get(f'{APP_PREFIX}/api/getWireguardConfigurationInfo')
def API_getConfigurationInfo():
    configurationName = request.args.get("configurationName")
    if not configurationName or configurationName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Please provide configuration name")
    return ResponseObject(data={
        "configurationInfo": WireguardConfigurations[configurationName],
        "configurationPeers": WireguardConfigurations[configurationName].getPeersList(),
        "configurationRestrictedPeers": WireguardConfigurations[configurationName].getRestrictedPeersList()
    })

@app.get(f'{APP_PREFIX}/api/getPeerHistoricalEndpoints')
def API_GetPeerHistoricalEndpoints():
    configurationName = request.args.get("configurationName")
    id = request.args.get('id')
    if not configurationName or not id:
        return ResponseObject(False, "Please provide configurationName and id")
    fp, p = WireguardConfigurations.get(configurationName).searchPeer(id)
    if not fp:
        return ResponseObject(False, "Peer does not exist")
    endpoints = p.getEndpoints()
    ips = [x['endpoint'] for x in endpoints]
    unique_ips = list(set(ips))
    def chunks(lst, size=100):
        for i in range(0, len(lst), size):
            yield lst[i:i + size]
    geo_cache = {}
    try:
        for batch in chunks(unique_ips, 100):
            r = requests.post(
                "http://ip-api.com/batch?fields=city,country,lat,lon,query",
                data=json.dumps(batch),
                timeout=5
            )
            r.raise_for_status()
            data = r.json()
            for item in data:
                geo_cache[item["query"]] = item
        geolocation = [geo_cache[ip] for ip in ips]
    except Exception as e:
        return ResponseObject(
            data={"endpoints": endpoints},
            message="Failed to request IP address geolocation. " + str(e)
        )
    return ResponseObject(data={
        "endpoints": endpoints,
        "geolocation": geolocation
    })

@app.get(f'{APP_PREFIX}/api/getPeerSessions')
def API_GetPeerSessions():
    configurationName = request.args.get("configurationName")
    id = request.args.get('id')
    try:
        startDate = request.args.get('startDate', None)
        endDate = request.args.get('endDate', None)
        
        if startDate is None:
            endDate = None
        else:
            startDate = datetime.strptime(startDate, "%Y-%m-%d")
            if endDate:
                endDate = datetime.strptime(endDate, "%Y-%m-%d")
                if startDate > endDate:
                    return ResponseObject(False, "startDate must be smaller than endDate")
    except Exception as e:
        return ResponseObject(False, "Dates are invalid")
    if not configurationName or not id:
        return ResponseObject(False, "Please provide configurationName and id")
    fp, p = WireguardConfigurations.get(configurationName).searchPeer(id)
    if fp:
        return ResponseObject(data=p.getSessions(startDate, endDate))
    return ResponseObject(False, "Peer does not exist")

@app.get(f'{APP_PREFIX}/api/getPeerTraffics')
def API_GetPeerTraffics():
    configurationName = request.args.get("configurationName")
    id = request.args.get('id')
    try:
        interval = request.args.get('interval', 30)
        startDate = request.args.get('startDate', None)
        endDate = request.args.get('endDate', None)
        if type(interval) is str:
            if not interval.isdigit():
                return ResponseObject(False, "Interval must be integers in minutes")
            interval = int(interval)
        if startDate is None:
            endDate = None
        else:
            startDate = datetime.strptime(startDate, "%Y-%m-%d")
            if endDate:
                endDate = datetime.strptime(endDate, "%Y-%m-%d")
                if startDate > endDate:
                    return ResponseObject(False, "startDate must be smaller than endDate")
    except Exception as e:
        return ResponseObject(False, "Dates are invalid" + e)
    if not configurationName or not id:
        return ResponseObject(False, "Please provide configurationName and id")
    fp, p = WireguardConfigurations.get(configurationName).searchPeer(id)
    if fp:
        return ResponseObject(data=p.getTraffics(interval, startDate, endDate))
    return ResponseObject(False, "Peer does not exist")

@app.get(f'{APP_PREFIX}/api/getPeerTrackingTableCounts')
def API_GetPeerTrackingTableCounts():
    configurationName = request.args.get("configurationName")
    if configurationName and configurationName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist")
    
    if configurationName:
        c = WireguardConfigurations.get(configurationName)
        return ResponseObject(data={
            "TrafficTrackingTableSize": c.getTransferTableSize(),
            "HistoricalTrackingTableSize": c.getHistoricalEndpointTableSize()
        })
    
    d = {}
    for i in WireguardConfigurations.keys():
        c = WireguardConfigurations.get(i)
        d[i] = {
            "TrafficTrackingTableSize": c.getTransferTableSize(),
            "HistoricalTrackingTableSize": c.getHistoricalEndpointTableSize()
        }
    return ResponseObject(data=d)

@app.get(f'{APP_PREFIX}/api/downloadPeerTrackingTable')
def API_DownloadPeerTackingTable():
    configurationName = request.args.get("configurationName")
    table = request.args.get('table')
    if configurationName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist")
    if table not in ['TrafficTrackingTable', 'HistoricalTrackingTable']:
        return ResponseObject(False, "Table does not exist")
    c = WireguardConfigurations.get(configurationName)
    return ResponseObject(
        data=c.downloadTransferTable() if table == 'TrafficTrackingTable' 
        else c.downloadHistoricalEndpointTable())

@app.post(f'{APP_PREFIX}/api/deletePeerTrackingTable')
def API_DeletePeerTrackingTable():
    data = request.get_json()
    configurationName = data.get('configurationName')
    table = data.get('table')
    if not configurationName or configurationName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist")
    if not table or table not in ['TrafficTrackingTable', 'HistoricalTrackingTable']:
        return ResponseObject(False, "Table does not exist")
    c = WireguardConfigurations.get(configurationName)
    return ResponseObject(
        status=c.deleteTransferTable() if table == 'TrafficTrackingTable'
        else c.deleteHistoryEndpointTable())

@app.get(f'{APP_PREFIX}/api/getDashboardTheme')
def API_getDashboardTheme():
    return ResponseObject(data=DashboardConfig.GetConfig("Server", "dashboard_theme")[1])

@app.get(f'{APP_PREFIX}/api/getDashboardVersion')
def API_getDashboardVersion():
    return ResponseObject(data=DashboardConfig.GetConfig("Server", "version")[1])

@app.post(f'{APP_PREFIX}/api/PeerScheduleJob')
@require_fields('Configuration', 'Peer', 'Field', 'Operator', 'Value', 'Action')
def API_savePeerScheduleJob():
    data = request.json

    configuration = WireguardConfigurations.get(data['Configuration'])
    if configuration is None:
        return ResponseObject(False, "Configuration does not exist", status_code=404)

    peerKey = unquote(data['Peer'])
    found, _ = configuration.searchPeer(peerKey)
    if not found:
        return ResponseObject(False, "Peer does not exist", status_code=404)

    jobID = data.get('JobID', str(uuid4()))
    if len(AllPeerJobs.searchJobById(jobID)) > 0:
        return ResponseObject(False, "Job already exists", status_code=409)

    success, result = AllPeerJobs.saveJob(PeerJob(
        jobID, data['Configuration'], peerKey, data['Field'], data['Operator'], data['Value'],
        datetime.now(), data.get('ExpireDate'), data['Action']))
    if success:
        return ResponseObject(success, data=result)
    return ResponseObject(success, message=result)

@app.put(f'{APP_PREFIX}/api/PeerScheduleJob')
@require_fields('JobID', 'Configuration', 'Peer', 'Field', 'Operator', 'Value', 'Action')
def API_updatePeerScheduleJob():
    data = request.json

    configuration = WireguardConfigurations.get(data['Configuration'])
    if configuration is None:
        return ResponseObject(False, "Configuration does not exist", status_code=404)

    peerKey = unquote(data['Peer'])
    found, _ = configuration.searchPeer(peerKey)
    if not found:
        return ResponseObject(False, "Peer does not exist", status_code=404)

    existing = AllPeerJobs.searchJobById(data['JobID'])
    if len(existing) == 0:
        return ResponseObject(False, "Job does not exist", status_code=404)

    success, result = AllPeerJobs.saveJob(PeerJob(
        data['JobID'], data['Configuration'], peerKey, data['Field'], data['Operator'], data['Value'],
        datetime.now(), data.get('ExpireDate'), data['Action']))
    if success:
        return ResponseObject(success, data=result)
    return ResponseObject(success, message=result)

@app.delete(f'{APP_PREFIX}/api/PeerScheduleJob')
@require_fields('JobID', 'Configuration', 'Peer')
def API_deletePeerScheduleJob():
    data = request.json

    configuration = WireguardConfigurations.get(data['Configuration'])
    if configuration is None:
        return ResponseObject(False, "Configuration does not exist", status_code=404)

    peerKey = unquote(data['Peer'])
    success, result = AllPeerJobs.deleteJob(PeerJob(
        data['JobID'], data['Configuration'], peerKey, data.get('Field', ''),
        data.get('Operator', ''), data.get('Value', ''),
        datetime.now(), data.get('ExpireDate'), data.get('Action', '')))
    if success:
        return ResponseObject(success, message="Job deleted successfully")
    return ResponseObject(success, message=result)

@app.get(f'{APP_PREFIX}/api/PeerScheduleJobLogs/<configName>')
def API_getPeerScheduleJobLogs(configName):
    if configName not in WireguardConfigurations.keys():
        return ResponseObject(False, "Configuration does not exist")
    data = request.args.get("requestAll")
    requestAll = False
    if data is not None and data == "true":
        requestAll = True
    return ResponseObject(data=AllPeerJobs.getPeerJobLogs(configName))

'''
Tools
'''

@app.get(f'{APP_PREFIX}/api/ping/getAllPeersIpAddress')
def API_ping_getAllPeersIpAddress():
    ips = {}
    for c in WireguardConfigurations.values():
        cips = {}
        for p in c.Peers:
            allowed_ip = p.allowed_ip.replace(" ", "").split(",")
            parsed = []
            for x in allowed_ip:
                try:
                    ip = ipaddress.ip_network(x, strict=False)
                    if ip.num_addresses == 1:
                        parsed.append(str(ip.network_address))
                except ValueError as e:
                    app.logger.error(f"Failed to parse IP address of {p.id} - {c.Name}")

            endpoint = p.endpoint.replace(" ", "").replace("(none)", "")
            if len(p.name) > 0:
                cips[f"{p.name} - {p.id}"] = {
                    "allowed_ips": parsed,
                    "endpoint": endpoint
                }
            else:
                cips[f"{p.id}"] = {
                    "allowed_ips": parsed,
                    "endpoint": endpoint
                }
        ips[c.Name] = cips
    return ResponseObject(data=ips)

import requests

@app.get(f'{APP_PREFIX}/api/ping/execute')
def API_ping_execute():
    if "ipAddress" in request.args.keys() and "count" in request.args.keys():
        ip = request.args['ipAddress']
        count = request.args['count']
        try:
            if ip is not None and len(ip) > 0 and count is not None and count.isnumeric():
                result = ping(ip, count=int(count), source=None)
                data = {
                    "address": result.address,
                    "is_alive": result.is_alive,
                    "min_rtt": result.min_rtt,
                    "avg_rtt": result.avg_rtt,
                    "max_rtt": result.max_rtt,
                    "package_sent": result.packets_sent,
                    "package_received": result.packets_received,
                    "package_loss": result.packet_loss,
                    "geo": None
                }
                try:
                    r = requests.get(f"http://ip-api.com/json/{result.address}?field=city")
                    data['geo'] = r.json()
                except Exception as e:
                    pass
                return ResponseObject(data=data)
            return ResponseObject(False, "Please specify an IP Address (v4/v6)")
        except Exception as exp:
            return ResponseObject(False, exp)
    return ResponseObject(False, "Please provide ipAddress and count")


@app.get(f'{APP_PREFIX}/api/traceroute/execute')
def API_traceroute_execute():
    if "ipAddress" in request.args.keys() and len(request.args.get("ipAddress")) > 0:
        ipAddress = request.args.get('ipAddress')
        try:
            tracerouteResult = traceroute(ipAddress, timeout=1, max_hops=64)
            result = []
            for hop in tracerouteResult:
                if len(result) > 1:
                    skipped = False
                    for i in range(result[-1]["hop"] + 1, hop.distance):
                        result.append(
                            {
                                "hop": i,
                                "ip": "*",
                                "avg_rtt": "*",
                                "min_rtt": "*",
                                "max_rtt": "*"
                            }
                        )
                        skip = True
                    if skipped: continue
                result.append(
                    {
                        "hop": hop.distance,
                        "ip": hop.address,
                        "avg_rtt": hop.avg_rtt,
                        "min_rtt": hop.min_rtt,
                        "max_rtt": hop.max_rtt
                    })
            try:
                r = requests.post(f"http://ip-api.com/batch?fields=city,country,lat,lon,query",
                                  data=json.dumps([x['ip'] for x in result]))
                d = r.json()
                for i in range(len(result)):
                    result[i]['geo'] = d[i]

                return ResponseObject(data=result)

            except Exception as e:
                app.logger.error(f"Failed to gather the geolocation data: {e}")
                return ResponseObject(data=result, message="Failed to request IP address geolocation")
    
        except Exception as e:
            app.logger.error(f"Failed to execute the traceroute: {e}")
            return ResponseObject(data=[], message="Failed to traceroute the given parameter")
    else:
        return ResponseObject(False, "Please provide ipAddress")

@app.get(f'{APP_PREFIX}/api/getDashboardUpdate')
def API_getDashboardUpdate():
    import urllib.request as req
    try:
        r = req.urlopen("https://api.github.com/repos/WGDashboard/WGDashboard/releases/latest", timeout=5).read()
        data = dict(json.loads(r))
        tagName = data.get('tag_name')
        htmlUrl = data.get('html_url')
        if tagName is not None and htmlUrl is not None:
            if version.parse(tagName) > version.parse(DashboardConfig.DashboardVersion):
                return ResponseObject(message=f"{tagName} is now available for update!", data=htmlUrl)
            else:
                return ResponseObject(message="You're on the latest version")
        return ResponseObject(False)
    except Exception as e:
        return ResponseObject(False, f"Request to GitHub API failed.")

'''
Sign Up
'''

@app.get(f'{APP_PREFIX}/api/isTotpEnabled')
def API_isTotpEnabled():
    return (
        ResponseObject(data=DashboardConfig.GetConfig("Account", "enable_totp")[1] and DashboardConfig.GetConfig("Account", "totp_verified")[1]))


@app.get(f'{APP_PREFIX}/api/Welcome_GetTotpLink')
def API_Welcome_GetTotpLink():
    if not DashboardConfig.GetConfig("Account", "totp_verified")[1]:
        DashboardConfig.SetConfig("Account", "totp_key", pyotp.random_base32(), True)
        return ResponseObject(
            data=pyotp.totp.TOTP(DashboardConfig.GetConfig("Account", "totp_key")[1]).provisioning_uri(
                issuer_name="WGDashboard"))
    return ResponseObject(False)


@app.post(f'{APP_PREFIX}/api/Welcome_VerifyTotpLink')
def API_Welcome_VerifyTotpLink():
    data = request.get_json()
    totp_code = str(data.get("totp", "")).strip()
    totpValid = pyotp.TOTP(
	DashboardConfig.GetConfig("Account", "totp_key")[1]
    ).verify(totp_code, valid_window=1)

    if totpValid:
        DashboardConfig.SetConfig("Account", "totp_verified", "true")
        DashboardConfig.SetConfig("Account", "enable_totp", "true")
        # Keep the multi-administrator table in sync, so the MFA gate is satisfied
        DashboardAdmins.SyncTotpFromConfig()
    return ResponseObject(totpValid)

@app.post(f'{APP_PREFIX}/api/Welcome_Finish')
def API_Welcome_Finish():
    data = request.get_json()
    if DashboardConfig.GetConfig("Other", "welcome_session")[1]:
        if data["username"] == "":
            return ResponseObject(False, "Username cannot be blank.")

        if data["newPassword"] == "" or len(data["newPassword"]) < 8:
            return ResponseObject(False, "Password must be at least 8 characters")

        # Refuse a collision *before* writing the ini: on a taken username, RenameFromConfig()
        # fails while SyncPasswordFromConfig() would still change that other account's password,
        # and the wizard would report success with the imported account left on admin/admin.
        requestedUsername = str(data["username"]).strip()
        iniUsername = DashboardConfig.GetConfig("Account", "username")[1]
        existing = DashboardAdmins.GetAdminByUsername(requestedUsername)
        if existing is not None and existing.get("Username") != iniUsername:
            return ResponseObject(False, "This username is already used by another administrator.")

        updateUsername, updateUsernameErr = DashboardConfig.SetConfig("Account", "username", data["username"])
        updatePassword, updatePasswordErr = DashboardConfig.SetConfig("Account", "password",
                                                                      {
                                                                          "newPassword": data["newPassword"],
                                                                          "repeatNewPassword": data["repeatNewPassword"],
                                                                          "currentPassword": "admin"
                                                                      })
        if not updateUsername or not updatePassword:
            return ResponseObject(False, f"{updateUsernameErr},{updatePasswordErr}".strip(","))

        DashboardAdmins.RenameFromConfig()
        DashboardAdmins.SyncPasswordFromConfig(data["newPassword"])
        DashboardConfig.SetConfig("Other", "welcome_session", False)
    return ResponseObject()

class Locale:
    def __init__(self):
        self.localePath = './static/locales/'
        self.activeLanguages = {}
        with open(os.path.join(f"{self.localePath}supported_locales.json"), "r") as f:
            self.activeLanguages = sorted(json.loads(''.join(f.readlines())), key=lambda x : x['lang_name'])
        
    def getLanguage(self) -> dict | None:
        currentLanguage = DashboardConfig.GetConfig("Server", "dashboard_language")[1]
        if currentLanguage == "en":
            return None
        if os.path.exists(os.path.join(f"{self.localePath}{currentLanguage}.json")):
            with open(os.path.join(f"{self.localePath}{currentLanguage}.json"), "r") as f:
                return dict(json.loads(''.join(f.readlines())))
        else:
            return None
    
    def updateLanguage(self, lang_id):
        if not os.path.exists(os.path.join(f"{self.localePath}{lang_id}.json")):
            DashboardConfig.SetConfig("Server", "dashboard_language", "en-US")
        else:
            DashboardConfig.SetConfig("Server", "dashboard_language", lang_id)
        
Locale = Locale()

@app.get(f'{APP_PREFIX}/api/locale')
def API_Locale_CurrentLang():    
    return ResponseObject(data=Locale.getLanguage())

@app.get(f'{APP_PREFIX}/api/locale/available')
def API_Locale_Available():
    return ResponseObject(data=Locale.activeLanguages)
        
@app.post(f'{APP_PREFIX}/api/locale/update')
def API_Locale_Update():
    data = request.get_json()
    if 'lang_id' not in data.keys():
        return ResponseObject(False, "Please specify a lang_id")
    Locale.updateLanguage(data['lang_id'])
    return ResponseObject(data=Locale.getLanguage())

@app.get(f'{APP_PREFIX}/api/email/ready')
def API_Email_Ready():
    return ResponseObject(EmailSender.is_ready())

@app.post(f'{APP_PREFIX}/api/email/send')
def API_Email_Send():
    data = request.get_json()
    if "Receiver" not in data.keys() or "Subject" not in data.keys():
        return ResponseObject(False, "Please at least specify receiver and subject")
    body = data.get('Body', '')
    subject = data.get('Subject','')
    download = None
    if ("ConfigurationName" in data.keys() 
            and "Peer" in data.keys()):
        if data.get('ConfigurationName') in WireguardConfigurations.keys():
            configuration = WireguardConfigurations.get(data.get('ConfigurationName'))
            attachmentName = ""
            if configuration is not None:
                fp, p = configuration.searchPeer(data.get('Peer'))
                if fp:
                    download = p.downloadPeer()
                    body = RenderSandboxedTemplate(body, peer=p.toJson(), configurationFile=download)
                    subject = RenderSandboxedTemplate(data.get('Subject', ''), peer=p.toJson(), configurationFile=download)
                    if data.get('IncludeAttachment', False):
                        u = str(uuid4())
                        peerName = p.toJson().get('name', '').strip()
                        attachmentName = f'{peerName if peerName else u}.conf'
                        with open(os.path.join('./attachments', attachmentName,), 'w+') as f:
                            f.write(download['file'])   
                        
    
    s, m = EmailSender.send(data.get('Receiver'), subject, body,  
                            data.get('IncludeAttachment', False), (attachmentName if download else ''))
    return ResponseObject(s, m)

@app.post(f'{APP_PREFIX}/api/email/preview')
def API_Email_PreviewBody():
    data = request.get_json()
    subject = data.get('Subject', '')
    body = data.get('Body', '')
    
    if ("ConfigurationName" not in data.keys() 
            or "Peer" not in data.keys() or data.get('ConfigurationName') not in WireguardConfigurations.keys()):
        return ResponseObject(False, "Please specify configuration and peer")
    
    configuration = WireguardConfigurations.get(data.get('ConfigurationName'))
    fp, p = configuration.searchPeer(data.get('Peer'))
    if not fp:
        return ResponseObject(False, "Peer does not exist")

    try:
        download = p.downloadPeer()
        return ResponseObject(data={
            "Body": RenderSandboxedTemplate(body, peer=p.toJson(), configurationFile=download),
            "Subject": RenderSandboxedTemplate(subject, peer=p.toJson(), configurationFile=download)
        })
    except Exception as e:
        return ResponseObject(False, message=str(e))

@app.get(f'{APP_PREFIX}/api/systemStatus')
def API_SystemStatus():
    return ResponseObject(data=SystemStatus)

@app.get(f'{APP_PREFIX}/api/protocolsEnabled')
def API_ProtocolsEnabled():
    return ResponseObject(data=ProtocolsEnabled())

'''
OIDC Controller
'''
@app.get(f'{APP_PREFIX}/api/oidc/toggle')
def API_OIDC_Toggle():
    data = request.args
    if not data.get('mode'):
        return ResponseObject(False, "Please provide mode")
    mode = data.get('mode')
    if mode == 'Client':
        DashboardConfig.SetConfig("OIDC", "client_enable", 
                                  not DashboardConfig.GetConfig("OIDC", "client_enable")[1])
    elif mode == 'Admin':
        DashboardConfig.SetConfig("OIDC", "admin_enable",
                                  not DashboardConfig.GetConfig("OIDC", "admin_enable")[1])
    else:
        return ResponseObject(False, "Mode does not exist")
    return ResponseObject()

@app.get(f'{APP_PREFIX}/api/oidc/status')
def API_OIDC_Status():
    data = request.args
    if not data.get('mode'):
        return ResponseObject(False, "Please provide mode")
    mode = data.get('mode')
    if mode == 'Client':
        return ResponseObject(data=DashboardConfig.GetConfig("OIDC", "client_enable")[1])
    elif mode == 'Admin':
        return ResponseObject(data=DashboardConfig.GetConfig("OIDC", "admin_enable")[1])
    return ResponseObject(False, "Mode does not exist")

'''
Client Controller
'''

@app.get(f'{APP_PREFIX}/api/clients/toggleStatus')
def API_Clients_ToggleStatus():
    DashboardConfig.SetConfig("Clients", "enable",
                              not DashboardConfig.GetConfig("Clients", "enable")[1])
    return ResponseObject(data=DashboardConfig.GetConfig("Clients", "enable")[1])


@app.get(f'{APP_PREFIX}/api/clients/allClients')
def API_Clients_AllClients():
    return ResponseObject(data=DashboardClients.GetAllClients())

@app.get(f'{APP_PREFIX}/api/clients/allClientsRaw')
def API_Clients_AllClientsRaw():
    return ResponseObject(data=DashboardClients.GetAllClientsRaw())

@app.post(f'{APP_PREFIX}/api/clients/assignClient')
def API_Clients_AssignClient():
    data = request.get_json()
    configurationName = data.get('ConfigurationName')
    id = data.get('Peer')
    client = data.get('ClientID')
    if not all([configurationName, id, client]):
        return ResponseObject(False, "Please provide all required fields")
    if not DashboardClients.GetClient(client):
        return ResponseObject(False, "Client does not exist")
    
    status, data = DashboardClients.AssignClient(configurationName, id, client)
    if not status:
        return ResponseObject(status, message="Client already assiged to this peer")
    
    return ResponseObject(data=data)

@app.post(f'{APP_PREFIX}/api/clients/unassignClient')
def API_Clients_UnassignClient():
    data = request.get_json()
    assignmentID = data.get('AssignmentID')
    if not assignmentID:
        return ResponseObject(False, "Please provide AssignmentID")
    return ResponseObject(status=DashboardClients.UnassignClient(assignmentID))

@app.get(f'{APP_PREFIX}/api/clients/assignedClients')
def API_Clients_AssignedClients():
    data = request.args
    configurationName = data.get('ConfigurationName')
    peerID = data.get('Peer')
    if not all([configurationName, id]):
        return ResponseObject(False, "Please provide all required fields")
    return ResponseObject(
        data=DashboardClients.GetAssignedPeerClients(configurationName, peerID))

@app.get(f'{APP_PREFIX}/api/clients/allConfigurationsPeers')
def API_Clients_AllConfigurationsPeers():
    c = {}
    for (key, val) in WireguardConfigurations.items():
        c[key] = list(map(lambda x : {
            "id": x.id,
            "name": x.name
        }, val.Peers))
    
    return ResponseObject(
        data=c
    )

@app.get(f'{APP_PREFIX}/api/clients/assignedPeers')
def API_Clients_AssignedPeers():
    data = request.args
    clientId = data.get("ClientID")
    if not clientId:
        return ResponseObject(False, "Please provide ClientID")
    if not DashboardClients.GetClient(clientId):
        return ResponseObject(False, "Client does not exist")
    d = DashboardClients.GetClientAssignedPeersGrouped(clientId)
    if d is None:
        return ResponseObject(False, "Client does not exist")
    return ResponseObject(data=d)

@app.post(f'{APP_PREFIX}/api/clients/generatePasswordResetLink')
def API_Clients_GeneratePasswordResetLink():
    data = request.get_json()
    clientId = data.get("ClientID")
    if not clientId:
        return ResponseObject(False, "Please provide ClientID")
    if not DashboardClients.GetClient(clientId):
        return ResponseObject(False, "Client does not exist")
    
    token = DashboardClients.GenerateClientPasswordResetToken(clientId)
    if token:
        return ResponseObject(data=token)
    return ResponseObject(False, "Failed to generate link")

@app.post(f'{APP_PREFIX}/api/clients/updateProfileName')
def API_Clients_UpdateProfile():
    data = request.get_json()
    clientId = data.get("ClientID")
    if not clientId:
        return ResponseObject(False, "Please provide ClientID")
    if not DashboardClients.GetClient(clientId):
        return ResponseObject(False, "Client does not exist")
    
    value = data.get('Name')
    return ResponseObject(status=DashboardClients.UpdateClientProfile(clientId, value))

@app.post(f'{APP_PREFIX}/api/clients/deleteClient')
def API_Clients_DeleteClient():
    data = request.get_json()
    clientId = data.get("ClientID")
    if not clientId:
        return ResponseObject(False, "Please provide ClientID")
    if not DashboardClients.GetClient(clientId):
        return ResponseObject(False, "Client does not exist")
    return ResponseObject(status=DashboardClients.DeleteClient(clientId))   

@app.get(f'{APP_PREFIX}/api/webHooks/getWebHooks')
def API_WebHooks_GetWebHooks():
    return ResponseObject(data=DashboardWebHooks.GetWebHooks())

@app.get(f'{APP_PREFIX}/api/webHooks/createWebHook')
def API_WebHooks_createWebHook():
    return ResponseObject(data=DashboardWebHooks.CreateWebHook().model_dump(
        exclude={'CreationDate'}
    ))

@app.post(f'{APP_PREFIX}/api/webHooks/updateWebHook')
def API_WebHooks_UpdateWebHook():
    data = request.get_json()
    status, msg = DashboardWebHooks.UpdateWebHook(data)
    return ResponseObject(status, msg)

@app.post(f'{APP_PREFIX}/api/webHooks/deleteWebHook')
def API_WebHooks_DeleteWebHook():
    data = request.get_json()
    status, msg = DashboardWebHooks.DeleteWebHook(data)
    return ResponseObject(status, msg)

@app.get(f'{APP_PREFIX}/api/webHooks/getWebHookSessions')
def API_WebHooks_GetWebHookSessions():
    webhookID = request.args.get('WebHookID')
    if not webhookID:
        return ResponseObject(False, "Please provide WebHookID")
    
    webHook = DashboardWebHooks.SearchWebHookByID(webhookID)
    if not webHook:
        return ResponseObject(False, "Webhook does not exist")
    
    return ResponseObject(data=DashboardWebHooks.GetWebHookSessions(webHook))
    

'''
Index Page
'''

@app.get(f'{APP_PREFIX}/')
def index():
    # The SPA shell must never be cached: it references the hashed bundles, and a stale
    # shell would keep loading an old frontend after an update.
    mfaSetupRequired = False
    try:
        if session.get("role") == "admin":
            currentAdmin = DashboardAdmins.GetAdmin(session.get("admin_id"))
            if currentAdmin is None and session.get("signInMethod") == "local":
                currentAdmin = DashboardAdmins.GetAdminByUsername(
                    DashboardConfig.GetConfig("Account", "username")[1])
                if currentAdmin is not None:
                    session["admin_id"] = currentAdmin.get("AdminID")
            if (currentAdmin is not None
                    and DashboardConfig.GetConfig("Server", "require_mfa")[1]
                    and not session.get("mfa_postponed")
                    and not (currentAdmin.get("TotpKey") and
                             int(currentAdmin.get("TotpVerified") or 0) == 1)):
                mfaSetupRequired = True
    except Exception as e:
        app.logger.error(f"[WGDashboard] Cannot resolve the MFA state for the index page: {e}")
    response = current_app.make_response(render_template(
        'index.html', APP_PREFIX=APP_PREFIX, MFA_SETUP_REQUIRED=mfaSetupRequired,
        BUILD_TAG=DASHBOARD_BUILD))
    response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response.headers['Pragma'] = 'no-cache'
    return response

if __name__ == "__main__":
    startThreads()
    DashboardPlugins.startThreads()
    app.run(host=app_ip, debug=False, port=app_port)

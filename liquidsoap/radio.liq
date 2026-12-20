# Skywave playout engine (Liquidsoap 2.3).
# The control app decides WHAT plays (the log); Liquidsoap handles HOW it plays:
# gapless crossfades, loudness, live DJ takeover, never-dead-air fallback, streaming.

settings.server.telnet.set(true)
settings.server.telnet.bind_addr.set("0.0.0.0")
settings.server.telnet.port.set(1234)
settings.log.stdout.set(true)
settings.log.file.set(false)
settings.log.level.set(3)

app_url = environment.get(default="http://app:8080", "APP_URL")
token = environment.get(default="changeme-internal", "PLAYOUT_TOKEN")
station = environment.get(default="Skywave Radio", "STATION_NAME")
auth_headers = [("X-Playout-Token", token)]

# Ask the control app for the next item in the log.
def next_request() =
  uri = string.trim(http.get(headers=auth_headers, timeout=10., "#{app_url}/playout/next"))
  if uri == "" or string.contains(prefix="<", uri) then
    log.important("Control app gave no next item; retrying")
    null()
  else
    request.create(uri)
  end
end

log_source = request.dynamic(id="log", prefetch=1, retry_delay=2., next_request)

# Loudness: apply ReplayGain/LUFS gain computed by the app (liq_amplify annotation).
log_source = amplify(1., override="liq_amplify", log_source)

# Smart crossfade between log items.
music = crossfade(id="music", fade_in=1.5, fade_out=3., duration=6., log_source)

# Live DJ: connect BUTT / Mixxx / OBS to port 8005, mount /live. Takes over instantly.
live = input.harbor(
  "live", port=8005, password=environment.get(default="changeme-live", "LIVE_DJ_PASSWORD")
)

# Emergency fallback so the stream is never silent.
emergency = single(id="emergency", "/etc/skywave/emergency.mp3")
emergency = fallback(track_sensitive=false, [emergency, blank()])

radio = fallback(id="radio", track_sensitive=false, [live, music, emergency])

# Tell the app what actually went to air.
def report(m) =
  is_live = live.is_ready()
  data = json.stringify({
    log_id = if is_live then "" else m["skywave_id"] end,
    filename = m["filename"],
    title = if is_live and m["title"] == "" then "Live show" else m["title"] end,
    artist = if is_live and m["artist"] == "" then "Live DJ" else m["artist"] end,
    source = if is_live then "live" else "log" end
  })
  thread.run(fun () -> begin
    ignore(http.post(headers=[("Content-Type", "application/json"), ...auth_headers],
                     data=data, "#{app_url}/playout/aired"))
  end)
end
radio.on_metadata(report)

server.register(description="Skip the current item", "skip", fun (_) -> begin
  music.skip()
  "OK"
end)

output.icecast(
  %mp3(bitrate=128, samplerate=44100, stereo=true),
  host="icecast", port=8000,
  password=environment.get(default="changeme-source", "ICECAST_SOURCE_PASSWORD"),
  mount="radio.mp3", name=station, description="#{station} - powered by Skywave",
  genre="Various", public=false,
  radio
)

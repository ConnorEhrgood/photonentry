# Axis controllers: time zone and time servers

Compiled 2026-12-22 from **public** Axis documents only. Nothing tried on a controller: **to be confirmed on the bench (GATE H)**.

| Key | Where |
|---|---|
| TIME | VAPIX Time API: https://developer.axis.com/vapix/network-video/time-api/ |
| NTP | VAPIX NTP API: https://developer.axis.com/vapix/network-video/ntp-api/ |
| DCT | Device configuration, Time API: https://developer.axis.com/vapix/device-configuration/time-api/ |

**Confirmed in the documents:**
- `POST /axis-cgi/time.cgi`, body `{"apiVersion": "1.0", "method": ..., "params": {...}}`. `getDateTimeInfo` returns `data` with `dateTime`
  (UTC), `localDateTime`, `timeZone` (IANA name), `dhcpTimeZone`... `setTimeZone {"timeZone": "Europe/Stockholm"}` returns the zone, clears a
  POSIX zone and turns off the network's (DHCP) time zone [TIME].
- `POST /axis-cgi/ntp.cgi`, the same envelope. `getNTPInfo` returns `data.client`: `enabled`, `serversSource` (`DHCP` or `static`),
  `staticServers`, `advertisedServers` (from DHCP), `synced` ("time has been synced with NTP after a reboot"), `timeOffset` (ms).
  `setNTPClientConfiguration {"enabled", "NTSEnabled", "serversSource", "staticServers"}` returns `{}` [NTP].
- Errors come with **HTTP 200** and `{"error": {"code", "message"}}` (4000 unknown method, 4004 invalid parameters) [TIME, NTP].
- Both are **deprecated** (since AXIS OS 12.4 and 12.11) in favor of `/config/rest/time/v2` (GET and PATCH) [TIME, NTP, DCT]. We use them because
  they are in every AXIS OS since 9.30 and 9.10. If the bench firmware does not have them, `acap/entry-link/app/clock.c` is the one file to change.

**UNVERIFIED, for the bench:**
1. Are both CGIs there on the A1610's VAPIX firmware track, and does the app's service account reach them on `http://127.0.0.12`?
2. The factory time zone, and the factory time servers (`serversSource`, and what happens on a network whose DHCP offers none).
3. Do door schedules and access schedules follow a changed time zone at once, without a restart? Both daylight-saving changes, and a holiday.
4. The clock after a power cut with no network, and how long until `synced`.
5. The clock wrong by 1, 5 and 60 minutes: what the app shows, and how long until it is right again.

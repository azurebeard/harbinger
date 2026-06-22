# Windows Event Ingestion

Harbinger is a syslog-shaped profiler — it doesn't speak Windows Event Forwarding (WEF/WEC) directly, and it never will. The right architecture for getting Windows events into Harbinger is the same one every Microsoft-shop SOC already uses: a Windows-side forwarder converts Windows events to JSON, sends them over the existing syslog transport, and Harbinger ingests them like any other syslog stream.

This document covers three operator paths:

1. [**NXLog** Community Edition](#nxlog-community-edition) → JSON-over-syslog → Harbinger
2. [**Winlogbeat**](#winlogbeat) → syslog forwarder → Harbinger
3. [**EVTX file replay**](#evtx-file-replay-offline) — `harbinger replay-evtx` for historic / forensic captures

All three end up at the same place: a `SyslogEvent.windows` sub-struct populated with `event_id`, `channel`, `provider`, `level`, `task`, and `event_data` — surfaced in `profile.json` as a per-source `windows` breakdown of top EventIDs, channels, and providers.

---

## NXLog Community Edition

NXLog CE is free, runs on Windows, and ships with everything needed to emit Windows events as JSON-over-syslog. The recipe below targets Harbinger's UDP listener on 514 / 1514.

**On each Windows host (or on a central WEC collector):**

```apache
# C:\Program Files (x86)\nxlog\conf\nxlog.conf

<Extension _json>
    Module      xm_json
</Extension>

# Tap the channels that matter for security profiling.
<Input eventlog_security>
    Module      im_msvistalog
    Query       <QueryList><Query Id="0"><Select Path="Security">*</Select></Query></QueryList>
</Input>

<Input eventlog_sysmon>
    Module      im_msvistalog
    Query       <QueryList><Query Id="0"><Select Path="Microsoft-Windows-Sysmon/Operational">*</Select></Query></QueryList>
</Input>

<Input eventlog_defender>
    Module      im_msvistalog
    Query       <QueryList><Query Id="0"><Select Path="Microsoft-Windows-Windows Defender/Operational">*</Select></Query></QueryList>
</Input>

<Input eventlog_system>
    Module      im_msvistalog
    Query       <QueryList><Query Id="0"><Select Path="System">*</Select></Query></QueryList>
</Input>

# Convert each event to JSON, prefix with an RFC 3164 syslog header, ship over UDP.
<Output harbinger>
    Module      om_udp
    Host        harbinger-collector.corp.local
    Port        514
    Exec        $raw_event = to_json();
    Exec        $raw_event = "<14>" + strftime($EventTime, "%b %d %H:%M:%S") + " " + $Hostname + " nxlog: " + $raw_event;
</Output>

<Route win_to_harbinger>
    Path        eventlog_security, eventlog_sysmon, eventlog_defender, eventlog_system => harbinger
</Route>
```

What Harbinger receives looks like:

```
<14>Oct 11 22:14:15 dc01.corp.local nxlog: {"EventTime":"2026-10-11 22:14:15","EventID":4624,"Channel":"Security","SourceName":"Microsoft-Windows-Security-Auditing","Task":"Logon","EventData":{"TargetUserName":"svc-backup","LogonType":"3","IpAddress":"10.0.0.42"},...}
```

Harbinger's parser detects the embedded JSON, extracts the Windows event fields, and the classifier sees a compact summary:

```
Windows event | id=4624 | channel=Security | provider=Microsoft-Windows-Security-Auditing | task=Logon | data={TargetUserName=svc-backup, LogonType=3, IpAddress=10.0.0.42}
```

**Volume tuning:** the Security channel on a domain controller produces thousands of events per minute. Either pre-filter at NXLog (`<Select Path="Security">*[System[(EventID=4624 or EventID=4625 or EventID=4688 or EventID=4720)]]</Select>`) or let Harbinger ingest everything and let the report tell you what to filter — the classifier will tier the noise correctly and the profile.json `windows.top_event_ids` histogram tells you which EventIDs dominate.

---

## Winlogbeat

Winlogbeat (Elastic) doesn't natively speak syslog, but you can chain it through a small syslog forwarder or use its `output.kafka` / `output.logstash` to route via Logstash → syslog. For simple deployments, a Logstash pipeline is the typical pattern.

**On each Windows host:**

```yaml
# C:\Program Files\Winlogbeat\winlogbeat.yml

winlogbeat.event_logs:
  - name: Security
  - name: System
  - name: Application
  - name: Microsoft-Windows-Sysmon/Operational
  - name: Microsoft-Windows-Windows Defender/Operational

output.logstash:
  hosts: ["logstash.corp.local:5044"]
```

**On the Logstash side:**

```ruby
# /etc/logstash/conf.d/winlogbeat-to-syslog.conf

input {
  beats { port => 5044 }
}

output {
  udp {
    host => "harbinger-collector.corp.local"
    port => 514
    # Emit ECS-flavoured JSON wrapped in an RFC 3164 syslog header.
    codec => line {
      format => "<14>%{[@timestamp]} %{[host][hostname]} winlogbeat: %{message}"
    }
  }
}
```

Winlogbeat's ECS shape (`event.code`, `winlog.channel`, `event.provider`, `winlog.event_data.*`) is the second format Harbinger recognises. Same end result — a populated `SyslogEvent.windows`.

---

## EVTX file replay (offline)

For historic captures (forensic investigations, archived audit data, classifier benchmarking), Harbinger can read `.evtx` files directly via the optional `evtx` extra:

```bash
pip install "harbinger[evtx]"

harbinger replay-evtx /path/to/Security.evtx \
  --config config/harbinger.yaml \
  --log-level INFO
```

The command iterates every record in the binary `.evtx` file, parses the Windows Event XML, decorates each record with a `WindowsEvent` struct, and pushes through the same classifier + accumulator pipeline used by syslog ingestion. After replay, render the profile report:

```bash
harbinger report --since 1d --output-dir ./reports
```

The resulting `profile.json` includes per-source `windows.top_event_ids` / `channels` / `providers` for every (source, log_type) row that was touched by EVTX records. EVTX-sourced events are stored alongside syslog-sourced events in the same SQLite accumulator — there's no separate database.

**When NOT to use replay-evtx:** real-time pipelines. The command is synchronous, single-threaded, and intended for batch processing of finite files. For live Windows event ingestion use NXLog or Winlogbeat above.

---

## What appears in the report

When Windows events flow through any of the three paths, `profile.json` per-source rows gain a `windows` sub-struct:

```json
{
  "source": "dc01.corp.local",
  "log_type": "windows-security-logon",
  "event_count": 1247,
  "byte_count": 892341,
  "signal_grade": "medium",
  "tier_recommendation": "analytics",
  "windows": {
    "top_event_ids": {
      "4624": 1102,
      "4625": 89,
      "4634": 56
    },
    "channels": {
      "Security": 1247
    },
    "providers": {
      "Microsoft-Windows-Security-Auditing": 1247
    }
  }
}
```

The Markdown report (v0.9.0+) renders the top 5 EventIDs inline in the per-source table when present.

## What's NOT in scope

- **No native WEC implementation.** Harbinger does not implement the WS-Management WEF endpoint. Use Windows Server's built-in WEC role for that — it's a tickbox feature in the OS — and forward downstream via one of the recipes above.
- **No active routing.** Harbinger is observe-only by design. The Windows event recommendations in the report are advisory; route or filter elsewhere if needed (e.g. NXLog `Exec` blocks, rsyslog `if` rules downstream of the report).
- **No per-EventID rule engine.** v0.9.0 ships few-shot anchors covering Security 4624, Sysmon 1, and Defender 1116. The classifier generalises from those to other EventIDs. A bundled rules table for known EventIDs is a v0.9.x candidate if real-world deployments need it.

## Troubleshooting

**The `windows` block isn't appearing in profile.json**

- Check `harbinger run` heartbeat logs for `events_received`. If events are arriving but `windows.event_id` histograms are empty, the JSON probably isn't being detected. Confirm the syslog message body contains a `{...}` JSON object with at least one of: `EventID`, `event.code` (dotted), `Channel`, `winlog.channel`.
- Verify with `harbinger replay <file>` against a captured syslog line — the `event.windows` field will be populated if the parser recognises it.

**NXLog is emitting events but Harbinger isn't seeing them**

- Confirm the listener bind: `harbinger run` logs `UDP syslog listener bound to <host>:<port>`. If the listener is on `127.0.0.1`, NXLog from another host can't reach it — change `listener.bind` to `0.0.0.0` (and pair with a firewall rule).
- UDP packet > MTU? Long Windows events can exceed 1500-byte UDP MTU. Switch the NXLog output module to `om_tcp` and Harbinger's `listener.transport` to `tcp` (or `both`).

**`harbinger replay-evtx` says `python-evtx is required`**

- Install the optional dep: `pip install "harbinger[evtx]"`. The runtime pipeline does not depend on it; only the replay-evtx command does.

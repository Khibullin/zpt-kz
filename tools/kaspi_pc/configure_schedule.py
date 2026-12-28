"""Apply the owner-approved M/W/F trigger to the existing Windows task only."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from xml.etree import ElementTree as ET

TASK = 'KaspiMonitor107Almaty'
NAMESPACE = 'http://schemas.microsoft.com/windows/2004/02/mit/task'
ALMATY = timezone(timedelta(hours=5))
DAYS = ('Monday', 'Wednesday', 'Friday')
ET.register_namespace('', NAMESPACE)


def tag(name):
    return '{' + NAMESPACE + '}' + name


def signature(element):
    if element is None:
        return None
    return (element.tag, dict(element.attrib), (element.text or '').strip(),
            [signature(child) for child in element])


def scheduled_xml(original, now=None):
    document = ET.fromstring(original)
    if document.tag != tag('Task'):
        raise ValueError('Unexpected scheduled task XML')
    triggers = document.find(tag('Triggers'))
    settings = document.find(tag('Settings'))
    if triggers is None or settings is None:
        raise ValueError('Missing task triggers or settings')
    for child in list(triggers):
        triggers.remove(child)
    trigger = ET.SubElement(triggers, tag('CalendarTrigger'))
    current = (now or datetime.now(ALMATY)).astimezone(ALMATY)
    boundary = current.replace(hour=2, minute=0, second=0, microsecond=0)
    while boundary <= current or boundary.weekday() not in (0, 2, 4):
        boundary += timedelta(days=1)
    ET.SubElement(trigger, tag('StartBoundary')).text = boundary.isoformat()
    ET.SubElement(trigger, tag('Enabled')).text = 'true'
    week = ET.SubElement(trigger, tag('ScheduleByWeek'))
    ET.SubElement(week, tag('WeeksInterval')).text = '1'
    days = ET.SubElement(week, tag('DaysOfWeek'))
    for day in DAYS:
        ET.SubElement(days, tag(day))
    enabled = settings.find(tag('Enabled'))
    if enabled is None:
        raise ValueError('Missing task enabled state')
    enabled.text = 'true'
    return ET.tostring(document, encoding='unicode')


def verify_task(actual_xml, expected_xml):
    actual, expected = ET.fromstring(actual_xml), ET.fromstring(expected_xml)
    for name in ('Actions', 'Principals'):
        if signature(actual.find(tag(name))) != signature(expected.find(tag(name))):
            raise ValueError('Task action or Windows identity changed')
    triggers = list(actual.find(tag('Triggers')))
    if len(triggers) != 1 or triggers[0].tag != tag('CalendarTrigger'):
        raise ValueError('Expected exactly one weekly trigger')
    trigger = triggers[0]
    if trigger.find(tag('Enabled')).text != 'true':
        raise ValueError('Weekly trigger is disabled')
    week = trigger.find(tag('ScheduleByWeek'))
    if week is None or week.find(tag('WeeksInterval')).text != '1':
        raise ValueError('Expected an every-week schedule')
    if {node.tag for node in week.find(tag('DaysOfWeek'))} != {tag(day) for day in DAYS}:
        raise ValueError('Expected Monday, Wednesday and Friday only')
    start = datetime.fromisoformat(trigger.find(tag('StartBoundary')).text).astimezone(ALMATY)
    if (start.hour, start.minute, start.second) != (2, 0, 0):
        raise ValueError('Expected 02:00 Almaty')
    actual_settings, expected_settings = actual.find(tag('Settings')), expected.find(tag('Settings'))
    for child in expected_settings:
        if signature(actual_settings.find(child.tag)) != signature(child):
            raise ValueError('Task settings were not preserved: ' + child.tag)


def powershell(code):
    prefix = "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false); "
    return subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', prefix + code],
                          check=True, capture_output=True, text=True, encoding='utf-8')


def main():
    if os.name != 'nt':
        raise RuntimeError('Run this file on the Windows PC with KaspiMonitor107')
    root = Path(os.environ['LOCALAPPDATA']) / 'KaspiMonitor107'
    if not (root / 'agent.py').is_file():
        raise RuntimeError('The existing KaspiMonitor107 installation was not found')
    export = "Export-ScheduledTask -TaskPath '\\' -TaskName '" + TASK + "'"
    original = powershell(export).stdout
    document = ET.fromstring(original)
    action = document.find('.//' + tag('Exec'))
    if action is None:
        raise RuntimeError('The task does not use the installed collector')
    program = Path(action.find(tag('Command')).text)
    arguments = action.find(tag('Arguments')).text or ''
    if program != root / 'venv' / 'Scripts' / 'python.exe' or str(root / 'agent.py') not in arguments:
        raise RuntimeError('Task action differs from the installed collector; no change made')
    expected = scheduled_xml(original)
    stamp = datetime.now(ALMATY).strftime('%Y%m%d-%H%M%S-%f')
    backup = root / ('task-before-mwf-' + stamp + '.xml')
    backup.write_text(original, encoding='utf-8-sig')
    target = root / 'task-mwf.xml'
    target.write_text(expected, encoding='utf-8-sig')
    literal = "'" + str(target).replace("'", "''") + "'"
    powershell("Register-ScheduledTask -TaskPath '\\' -TaskName '" + TASK +
               "' -Xml (Get-Content -LiteralPath " + literal + " -Raw -Encoding UTF8) -Force | Out-Null")
    actual = powershell(export).stdout
    verify_task(actual, expected)
    info = powershell("$t=Get-ScheduledTask -TaskPath '\\' -TaskName '" + TASK +
        "'; $i=Get-ScheduledTaskInfo -TaskPath '\\' -TaskName '" + TASK +
        "'; [pscustomobject]@{Enabled=$t.Settings.Enabled; State=[string]$t.State; NextRun=$i.NextRunTime.ToString('o')} | ConvertTo-Json").stdout
    receipt = {'task': TASK, 'verified_at': datetime.now(ALMATY).isoformat(),
               'timezone': 'Asia/Almaty', 'days': list(DAYS), 'time': '02:00',
               'backup': str(backup), **json.loads(info)}
    if receipt.get('Enabled') is not True:
        raise RuntimeError('The task is still disabled; check Task Scheduler')
    (root / 'schedule_status.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
    print('VERIFIED: Monday, Wednesday, Friday at 02:00 Almaty (UTC+5).')
    print('Next run (Windows local time): ' + receipt['NextRun'])
    print('Connection, collector code, results and task action preserved.')
    print('Receipt: ' + str(root / 'schedule_status.json'))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print('Schedule was not verified: ' + str(exc))
        sys.exit(1)

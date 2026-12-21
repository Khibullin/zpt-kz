"""Bounded, durable recovery for transient failures; no access-control retries."""
from datetime import datetime, timezone, timedelta
import json
import logging
from pathlib import Path
import time
import requests

DELAYS = (60, 120, 300, 600, 900)


class RetryableError(RuntimeError):
    pass


def transient(exc):
    return isinstance(exc, (RetryableError, requests.Timeout, requests.ConnectionError)) and not isinstance(exc, requests.exceptions.SSLError)


def run(operation, root, key):
    """Keep retry budget and next attempt time even if Windows restarts Python."""
    from agent import write_json
    path=Path(root)/'recovery.json'
    try:
        state=json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        state={}
    if state.get('key') != key or state.get('status') in ('complete','stopped'):
        state={'key':key,'attempt':0,'status':'running'}
    while True:
        if state.get('status')=='exhausted':
            raise RuntimeError('Автовосстановление исчерпано; прогресс сохранён. См. recovery.json')
        if state.get('status')=='waiting':
            remaining=(datetime.fromisoformat(state['retry_at'])-datetime.now(timezone.utc)).total_seconds()
            if remaining>0:
                time.sleep(remaining)
        # Consume an attempt BEFORE starting so process crashes cannot reset the budget.
        attempt=state.get('attempt',0)
        if attempt>len(DELAYS):
            state.update(status='exhausted');write_json(path,state)
            continue
        state.update(status='running',attempt=attempt+1,started_at=datetime.now(timezone.utc).isoformat())
        write_json(path,state)
        try:
            result=operation()
        except KeyboardInterrupt:
            state.update(status='cancelled');write_json(path,state)
            raise
        except Exception as exc:
            state.update(error=f'{type(exc).__name__}: {exc}'[:500])
            if not transient(exc):
                state.update(status='stopped');write_json(path,state)
                raise
            if attempt==len(DELAYS):
                state.update(status='exhausted');write_json(path,state)
                raise RuntimeError('Не удалось восстановить соединение; прогресс сохранён. '+str(exc)) from exc
            delay=DELAYS[attempt]
            state.update(status='waiting',retry_at=(datetime.now(timezone.utc)+timedelta(seconds=delay)).isoformat())
            write_json(path,state)
            logging.warning('Автовосстановление: %s. Продолжу через %s сек. (%s/%s)',exc,delay,attempt+1,len(DELAYS))
        else:
            state.update(status='complete',completed_at=datetime.now(timezone.utc).isoformat())
            write_json(path,state)
            return result


def configure_task(root):
    """Preserve the existing trigger and identity; add bounded crash restarts only."""
    import subprocess
    from xml.etree import ElementTree as ET
    task='KaspiMonitor107Almaty'
    command=['powershell.exe','-NoProfile','-NonInteractive','-Command']
    export="$ErrorActionPreference='Stop'; [Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false); Export-ScheduledTask -TaskName '"+task+"'"
    result=subprocess.run(command+[export],check=True,capture_output=True,text=True,encoding='utf-8')
    document=ET.fromstring(result.stdout)
    namespace='http://schemas.microsoft.com/windows/2004/02/mit/task'
    ET.register_namespace('',namespace)
    tag=lambda name:'{'+namespace+'}'+name
    settings=document.find(tag('Settings'))
    if settings is None:
        raise RuntimeError('В задаче отсутствуют настройки; расписание не изменено')
    old=settings.find(tag('RestartOnFailure'))
    if old is not None:
        settings.remove(old)
    restart=ET.SubElement(settings,tag('RestartOnFailure'))
    ET.SubElement(restart,tag('Interval')).text='PT5M'
    ET.SubElement(restart,tag('Count')).text='3'
    path=Path(root)/'task-recovery.xml'
    path.write_text(ET.tostring(document,encoding='unicode'),encoding='utf-8-sig')
    literal="'"+str(path).replace("'","''")+"'"
    script="$ErrorActionPreference='Stop'; Register-ScheduledTask -TaskName '"+task+"' -Xml (Get-Content -LiteralPath "+literal+" -Raw -Encoding UTF8) -Force | Out-Null"
    subprocess.run(command+[script],check=True,capture_output=True,text=True)
    verified=subprocess.run(command+[export],check=True,capture_output=True,text=True,encoding='utf-8')
    actual=ET.fromstring(verified.stdout)
    def signature(element):
        if element is None:
            return None
        return (element.tag,element.attrib,(element.text or '').strip(),[signature(child) for child in element])
    if (actual.find('.//'+tag('RestartOnFailure')+'/'+tag('Count')).text!='3'
            or actual.find('.//'+tag('RestartOnFailure')+'/'+tag('Interval')).text!='PT5M'
            or any(signature(actual.find(tag(section)))!=signature(document.find(tag(section)))
                   for section in ('Triggers','Actions','Principals'))):
        raise RuntimeError('Не подтверждены настройки восстановления планировщика')

"""One-time Windows setup; no admin elevation or site/Windows password storage."""
from datetime import datetime, timedelta, timezone
from getpass import getpass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv
import webbrowser
from xml.etree import ElementTree as ET

TASK = 'KaspiMonitor107Almaty'
SITE = 'https://zpt.kz/office/repricer/pc-collector/'


def powershell(code):
    return subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',code],
                          check=True, capture_output=True, text=True)


def ps_literal(value):
    return "'" + str(value).replace("'", "''") + "'"


def task_xml(root, sid, daily=False, hour=2):
    namespace = 'http://schemas.microsoft.com/windows/2004/02/mit/task'
    ET.register_namespace('', namespace)
    def node(parent, name, text=None, **attrs):
        result = ET.SubElement(parent, '{'+namespace+'}'+name, attrs)
        if text is not None:
            result.text = str(text)
        return result
    task = ET.Element('{'+namespace+'}Task', version='1.2')
    node(node(task,'RegistrationInfo'),'Description','Kaspi: 107 products, Almaty, observations only')
    triggers = node(task,'Triggers')
    trigger = node(triggers, 'CalendarTrigger')
    local = datetime.now(timezone(timedelta(hours=5)))
    boundary = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    if boundary <= local:
        boundary += timedelta(days=1)
    node(trigger,'StartBoundary',boundary.isoformat())
    node(trigger,'Enabled','true')
    if daily:
        node(node(trigger,'ScheduleByDay'),'DaysInterval',1)
    else:
        schedule=node(trigger,'ScheduleByWeek')
        node(schedule,'WeeksInterval',1)
        days=node(schedule,'DaysOfWeek')
        for day in ('Monday','Wednesday','Friday'):
            node(days,day)
    principal=node(node(task,'Principals'),'Principal',id='Owner')
    node(principal,'UserId',sid)
    node(principal,'LogonType','InteractiveToken')
    node(principal,'RunLevel','LeastPrivilege')
    settings=node(task,'Settings')
    for name,value in [('MultipleInstancesPolicy','IgnoreNew'),('DisallowStartIfOnBatteries','false'),
            ('StopIfGoingOnBatteries','false'),('StartWhenAvailable','true'),
            ('RunOnlyIfNetworkAvailable','true'),('WakeToRun','true'),('Enabled','true'),
            ('ExecutionTimeLimit','PT2H')]:
        node(settings,name,value)
    restart=node(settings,'RestartOnFailure')
    node(restart,'Interval','PT5M')
    node(restart,'Count','3')
    action=node(node(task,'Actions',Context='Owner'),'Exec')
    node(action,'Command',root/'venv'/'Scripts'/'python.exe')
    node(action,'Arguments','"'+str(root/'agent.py')+'"')
    node(action,'WorkingDirectory',root)
    return ET.tostring(task,encoding='unicode')


def main():
    if os.name != 'nt':
        raise RuntimeError('Install on your Windows computer')
    source=Path(__file__).resolve().parent
    root=Path(os.environ['LOCALAPPDATA'])/'KaspiMonitor107'
    root.mkdir(exist_ok=True)
    for name in ('agent.py','kaspi_http.py','card_details.py','recovery.py','update_and_run.py','README_RU.txt','RUN_NOW.cmd','DISABLE_AUTO.cmd'):
        if (source/name).resolve() != (root/name).resolve():
            shutil.copy2(source/name,root/name)
    print('Подготовка Python...')
    if not (root/'venv'/'Scripts'/'python.exe').exists():
        venv.EnvBuilder(with_pip=True).create(root/'venv')
    python=root/'venv'/'Scripts'/'python.exe'
    # The base Python need not have requests installed. Continue setup inside
    # the venv whose dependencies we just installed, including interactive input.
    if Path(sys.executable).resolve() != python.resolve():
        subprocess.run([str(python),'-m','pip','install','-r',str(source/'requirements.txt')],check=True)
        subprocess.run([str(python),str(source/'setup.py')],check=True)
        return
    sys.path.insert(0,str(root))
    from agent import api, protect
    connection=root/'connection.dpapi'
    if connection.exists():
        token=protect(connection.read_bytes(),decrypt=True).decode()
    else:
        token = ''
    if token:
        try:
            manifest=api(token,'manifest/')
        except RuntimeError as exc:
            if 'HTTP 401' not in str(exc):
                raise
            token = ''
    if not token:
        print('Откроется ZPT.KZ. Войдите, нажмите «Создать ключ для компьютера».')
        print('Скопируйте ключ и вставьте сюда. Пароль сайта вводить не нужно.')
        webbrowser.open(SITE)
        token=getpass('Ключ подключения (ввод скрыт): ').strip()
        manifest=api(token,'manifest/')
    if len(manifest.get('products',[])) != 107 or manifest.get('city_id') != '750000000':
        raise RuntimeError('Site manifest must contain 107 products / Almaty')
    connection.write_bytes(protect(token.encode()))
    choice='1'  # Owner approved Monday/Wednesday/Friday, 02:00 Almaty, 28.12.2026.
    print('Расписание: понедельник, среда, пятница в 02:00 по Алматы.')
    sid=powershell('[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value').stdout.strip()
    xml=task_xml(root,sid,daily=choice!='1',hour=9 if choice=='3' else 2)
    xml_path=root/'task.xml'
    xml_path.write_text(xml,encoding='utf-8-sig')
    powershell("$ErrorActionPreference='Stop'; Register-ScheduledTask -TaskName "
               + ps_literal(TASK) + " -Xml (Get-Content -LiteralPath "+ps_literal(xml_path)
               +" -Raw -Encoding UTF8) -Force | Out-Null")
    result=powershell("Get-ScheduledTask -TaskName "+ps_literal(TASK)+" | Select-Object TaskName,State | ConvertTo-Json")
    status={'task':json.loads(result.stdout),'schedule':choice,'installed_at':datetime.now(timezone.utc).isoformat()}
    (root/'setup_status.json').write_text(json.dumps(status),encoding='utf-8')
    # Validate registration before launching the first full pass.
    if status['task']['TaskName'] != TASK:
        raise RuntimeError('Scheduled task was not verified')
    print('Автозапуск зарегистрирован. Время — Алматы (UTC+5).')
    print('ПК должен быть включён; сеанс Windows — открыт (можно заблокировать экран).')
    powershell('Start-ScheduledTask -TaskName '+ps_literal(TASK))
    print('Первый полный сбор запущен через планировщик. Результат появится в репрайсинге.')
    print('Папка программы: '+str(root))
    webbrowser.open(SITE)


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        print('Установка не завершена: '+str(exc))
        sys.exit(1)



from datetime import datetime
from pathlib import Path
import importlib.util
import unittest
from xml.etree import ElementTree as ET

import configure_schedule as schedule

spec = importlib.util.spec_from_file_location('pc_setup_schedule', Path(__file__).with_name('setup.py'))
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


class ScheduleTests(unittest.TestCase):
    def test_new_installs_default_to_weekly(self):
        task = ET.fromstring(setup.task_xml(Path('C:/Users/Owner/KaspiMonitor107'), 'synthetic-SID'))
        days = task.find('.//' + schedule.tag('DaysOfWeek'))
        self.assertEqual([node.tag for node in days], [schedule.tag(day) for day in schedule.DAYS])
        self.assertIsNone(task.find('.//' + schedule.tag('ScheduleByDay')))

    def test_daily_task_changes_only_triggers_and_enabled_flag(self):
        original = setup.task_xml(Path('C:/Users/Owner/KaspiMonitor107'), 'synthetic-SID', daily=True)
        source = ET.fromstring(original)
        source.find('.//' + schedule.tag('Settings') + '/' + schedule.tag('Enabled')).text = 'false'
        original = ET.tostring(source, encoding='unicode')
        actual = schedule.scheduled_xml(original, datetime(2026, 12, 28, 15, tzinfo=schedule.ALMATY))
        result = ET.fromstring(actual)
        for name in ('Actions', 'Principals', 'RegistrationInfo'):
            self.assertEqual(schedule.signature(source.find(schedule.tag(name))),
                             schedule.signature(result.find(schedule.tag(name))))
        for setting in source.find(schedule.tag('Settings')):
            if setting.tag != schedule.tag('Enabled'):
                self.assertEqual(schedule.signature(setting), schedule.signature(result.find(schedule.tag('Settings')).find(setting.tag)))
        self.assertEqual(result.find('.//' + schedule.tag('StartBoundary')).text, '2026-12-30T02:00:00+05:00')
        schedule.verify_task(actual, actual)

    def test_next_occurrence_before_and_after_two_and_over_weekend(self):
        original = setup.task_xml(Path('C:/Users/Owner/KaspiMonitor107'), 'synthetic-SID')
        for current, expected in [('2026-12-28T01:00:00+05:00', '2026-12-28T02:00:00+05:00'),
                                  ('2026-12-30T02:00:00+05:00', '2027-01-01T02:00:00+05:00'),
                                  ('2027-01-01T03:00:00+05:00', '2027-01-04T02:00:00+05:00')]:
            with self.subTest(current=current):
                actual = schedule.scheduled_xml(original, datetime.fromisoformat(current))
                self.assertEqual(ET.fromstring(actual).find('.//' + schedule.tag('StartBoundary')).text, expected)

    def test_verification_rejects_wrong_days_time_and_action(self):
        original = setup.task_xml(Path('C:/Users/Owner/KaspiMonitor107'), 'synthetic-SID')
        expected = schedule.scheduled_xml(original)
        for xpath, value in [('.//' + schedule.tag('StartBoundary'), '2026-12-30T03:00:00+05:00'),
                             ('.//' + schedule.tag('WeeksInterval'), '2'),
                             ('.//' + schedule.tag('Command'), 'unexpected.exe')]:
            document = ET.fromstring(expected)
            document.find(xpath).text = value
            with self.assertRaises(ValueError):
                schedule.verify_task(ET.tostring(document, encoding='unicode'), expected)
        document = ET.fromstring(expected)
        days = document.find('.//' + schedule.tag('DaysOfWeek'))
        ET.SubElement(days, schedule.tag('Tuesday'))
        with self.assertRaises(ValueError):
            schedule.verify_task(ET.tostring(document, encoding='unicode'), expected)


if __name__ == '__main__':
    unittest.main()

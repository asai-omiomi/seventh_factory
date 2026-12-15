import datetime

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .models import (
    CustomerModel, CustomerPatternModel, CustomerRecordModel, CustomerWorkStatusEnum,
    OfficeHolidayModel, StaffModel, StaffPatternModel, StaffRecordModel, StaffWorkStatusEnum,
)
from .services.create_records_common import create_records

# 2027-01-04(月) は祝日ではない平日
WEEKDAY = datetime.date(2027, 1, 4)


class OfficeHolidayTests(TestCase):

    def setUp(self):
        self.user = User.objects.create_superuser('admin', password='pw', last_name='管理者')
        self.client.force_login(self.user)

        self.staff = StaffModel.objects.create(name='スタッフA')
        self.customer = CustomerModel.objects.create(name='利用者A')
        StaffPatternModel.objects.create(staff=self.staff, weekday=1, work_status=StaffWorkStatusEnum.ON)
        CustomerPatternModel.objects.create(customer=self.customer, weekday=1, work_status=CustomerWorkStatusEnum.OFFICE)

    def test_normal_weekday_uses_pattern(self):
        create_records('test', WEEKDAY)
        self.assertEqual(StaffRecordModel.objects.get(work_date=WEEKDAY).work_status, StaffWorkStatusEnum.ON)
        self.assertEqual(CustomerRecordModel.objects.get(work_date=WEEKDAY).work_status, CustomerWorkStatusEnum.OFFICE)

    def test_office_holiday_creates_off_records(self):
        OfficeHolidayModel.objects.create(date=WEEKDAY, name='年末年始')
        create_records('test', WEEKDAY)
        self.assertEqual(StaffRecordModel.objects.get(work_date=WEEKDAY).work_status, StaffWorkStatusEnum.OFF)
        self.assertEqual(CustomerRecordModel.objects.get(work_date=WEEKDAY).work_status, CustomerWorkStatusEnum.OFF)

    def test_manual_create_respects_office_holiday(self):
        OfficeHolidayModel.objects.create(date=WEEKDAY)
        self.client.post(reverse('create_records', args=[WEEKDAY.isoformat()]))
        self.assertEqual(StaffRecordModel.objects.get(work_date=WEEKDAY).work_status, StaffWorkStatusEnum.OFF)

    def test_add_range_and_warn_existing(self):
        create_records('test', WEEKDAY)
        res = self.client.post(reverse('sysad_holiday_add'), {
            'start_date': '2027-01-02', 'end_date': '2027-01-04', 'name': '年末年始',
        }, follow=True)
        self.assertEqual(OfficeHolidayModel.objects.count(), 3)
        msgs = [str(m) for m in res.context['messages']]
        self.assertTrue(any('01/04' in m and 'すでに勤務データ' in m for m in msgs))

    def test_add_invalid_range(self):
        self.client.post(reverse('sysad_holiday_add'), {
            'start_date': '2027-01-04', 'end_date': '2027-01-02',
        })
        self.assertEqual(OfficeHolidayModel.objects.count(), 0)

    def test_delete(self):
        h = OfficeHolidayModel.objects.create(date=WEEKDAY)
        self.client.post(reverse('sysad_holiday_delete'), {'holiday_id': h.id})
        self.assertFalse(OfficeHolidayModel.objects.exists())

    def test_pages_render(self):
        OfficeHolidayModel.objects.create(date=WEEKDAY, name='年末年始')
        res = self.client.get(reverse('sysad'))
        self.assertEqual(res.status_code, 200)
        res = self.client.get(reverse('info', args=[WEEKDAY.isoformat()]))
        self.assertContains(res, '事業所休日（年末年始）')

    def test_sysad_create_record_range(self):
        OfficeHolidayModel.objects.create(date=WEEKDAY)
        self.client.post(reverse('sysad_create_record'), {
            'start_date': '2027-01-04', 'end_date': '2027-01-05',
        })
        self.assertEqual(StaffRecordModel.objects.get(work_date=WEEKDAY).work_status, StaffWorkStatusEnum.OFF)
        self.assertTrue(StaffRecordModel.objects.filter(work_date=datetime.date(2027, 1, 5)).exists())

    def test_sysad_create_record_invalid_range(self):
        self.client.post(reverse('sysad_create_record'), {
            'start_date': '2027-01-05', 'end_date': '2027-01-04',
        })
        self.assertFalse(StaffRecordModel.objects.exists())

    def test_sysad_section_order(self):
        html = self.client.get(reverse('sysad')).content.decode()
        order = [html.index(t) for t in ['事業所休日の設定', 'データの自動作成設定', '勤務データの作成', '勤務データの削除']]
        self.assertEqual(order, sorted(order))

from django.shortcuts import render, redirect,get_object_or_404
from django.views.generic.base import TemplateView
from .models import CustomerModel,CustomerRecordModel,StaffModel,StaffPatternModel, CustomerPatternModel, StaffRecordModel, StaffSessionRecordModel,CustomerSessionRecordModel,CustomerSessionPatternModel,TransportPatternModel,StaffSessionPatternModel,TransportRecordModel,WeekdayEnum, PlaceModel, PlaceRemarksModel, SysAdModel, DayModel, OfficeHolidayModel, TransportMeansEnum,TransportTypeEnum,StaffWorkStatusEnum, CustomerWorkStatusEnum, CurrentStatusEnum, WORK_SESSION_COUNT
from .forms import CustomerPatternForm,PlaceRemarksForm,StaffForm,StaffRecordForm,CustomerForm,CustomerSessionPatternForm,CustomerSessionRecordForm,StaffSessionRecordForm,TransportPatternForm,TransportRecordForm,StaffSessionPatternForm,CustomerRecordForm,StaffPatternForm,CalendarForm,OutputForm, SysAdForm, DayForm, OfficeHolidayForm, CreateRecordForm
import datetime
from dateutil.relativedelta import relativedelta
from django.http import HttpResponse
from django.urls import reverse
import csv
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth import update_session_auth_hash
from django.db import transaction
from django.utils import timezone
from django.contrib import messages
from app.services.create_records_common import create_records_by_pattern, create_records_off_day, save_change_history, create_records, is_office_holiday
from datetime import date
from django.db.models import Q

class IndexView(TemplateView):
    template_name = 'app/index.html'

def info(request, work_date=None):

    if work_date:
        work_date = date.fromisoformat(work_date)
    else:
        work_date = timezone.localdate()

    calendar_form = CalendarForm(initial_date=work_date)

    day, _ = DayModel.objects.get_or_create(work_date=work_date)

    notice_form = DayForm(instance=day)

    # 全体情報
    info = _build_info(work_date)
    office_customer_number = _get_office_customer_number(work_date)

    # 送迎情報
    transport_table_rows = _build_transport_table_rows(work_date)

    # 事業所休日
    office_holiday = OfficeHolidayModel.objects.filter(date=work_date).first()

    return render(request,'app/info.html',{
        'work_date':work_date,
        'calendar_form':calendar_form,
        'notice_form':notice_form,
        'info': info,
        'office_customer_number':office_customer_number,
        'transport_table_rows': transport_table_rows, 
        'office_holiday': office_holiday,
        'current_status_staff_choices': staff_current_status_choices(),
        'current_status_customer_choices': customer_current_status_choices(),
        })

def _get_office_customer_number(work_date):
    return CustomerRecordModel.objects.filter(
        work_date=work_date,
        work_status=CustomerWorkStatusEnum.OFFICE
        ).count

def _update_session_current_status(
    request,
    *,
    member_type,
    member_id,
    work_date,
    prev_status,
    new_status,
):

    special_statuses = [CurrentStatusEnum.HOME, CurrentStatusEnum.ABSENT]

    if member_type == "staff":
        record = StaffRecordModel.objects.get(
            staff_id=member_id,
            work_date=work_date,
        )
        session_model = StaffSessionRecordModel

        record_status_mapping = {
            CurrentStatusEnum.ABSENT: StaffWorkStatusEnum.OFF
        }

        prev_status_label = dict(staff_current_status_choices()).get(prev_status)
        new_status_label = dict(staff_current_status_choices()).get(new_status)

    elif member_type == "customer":
        record = CustomerRecordModel.objects.get(
            customer_id=member_id,
            work_date=work_date,
        )
        session_model = CustomerSessionRecordModel
        
        record_status_mapping = {
            CurrentStatusEnum.HOME: CustomerWorkStatusEnum.HOME,
            CurrentStatusEnum.ABSENT: CustomerWorkStatusEnum.OFF
        }

        prev_status_label = dict(customer_current_status_choices()).get(prev_status)
        new_status_label = dict(customer_current_status_choices()).get(new_status)

    else:
        raise ValueError("invalid member_type")
    
    # 更新
    record.current_status = new_status

    if new_status not in special_statuses:
        # 通常の更新
        if new_status == CurrentStatusEnum.WORKING:
            if record.clock_in_time is None:
                record.clock_in_time = timezone.localtime().replace(second=0, microsecond=0)

        elif new_status == CurrentStatusEnum.FINISHED:
            if record.clock_out_time is None:
                record.clock_out_time = timezone.localtime().replace(second=0, microsecond=0)           

        record.save()

    else:
        # 在宅・休みの場合:全セッションを初期化
        sessions = session_model.objects.filter(
            record=record,
        )

        sessions.update(
            place=None,
            start_time=None,
            end_time=None
        )

        # 利用者の場合は送迎情報も初期化
        if member_type == "customer":
            transports = TransportRecordModel.objects.filter(record=record)

            for transport in transports:
                if transport.is_changed_today == False:
                    transport.is_changed_today = _is_changed_today(
                        [transport.transport_means, transport.place, transport.staff, transport.remarks],
                        [None, '', None, ''],
                        work_date
                    )
                transport.transport_means = None
                transport.place = ''
                transport.staff = None
                transport.remarks = ''
                transport.save()

        record.work_status = record_status_mapping[new_status]
        if record.is_work_status_changed_today == False:
            record.is_work_status_changed_today = _is_changed_today(prev_status, new_status, work_date)

        record.save()

    # 変更履歴を保存
    if new_status != prev_status:
        content_text = f"[{_get_change_text(prev_status_label, new_status_label)}]"

        save_change_history(
            request.user.last_name, 
            record=record, 
            content_text=content_text,
            )

def _is_changed_today(prev, new, work_date):

    if isinstance(work_date, str):
        work_date = datetime.datetime.strptime(work_date, "%Y-%m-%d").date()

    # 当日の変更でなければ変更ありにしない
    if work_date != timezone.localdate():
        return False
    
    return _is_changed(prev, new)

def _is_changed(prev, new):
    # None 同士は変更なし
    if prev is None and new is None:
        return False
    
    # 複数値（list / tuple / set）
    if isinstance(prev, (list, tuple, set)) and isinstance(new, (list, tuple, set)):
        return set(prev) != set(new)

    # 値が異なっていたら変更あり    
    return prev != new

def _build_info(work_date):

    staff_records = (
        StaffRecordModel.objects
        .filter(work_date=work_date)
        .filter(
            Q(staff__is_resigned=False) |
            Q(staff__resigned_date__gte=work_date)
        )
        .order_by('staff__order')
    )

    customer_records = (
        CustomerRecordModel.objects
        .filter(work_date=work_date)
        .filter(
            Q(customer__is_resigned=False) |
            Q(customer__resigned_date__gte=work_date)
        )
        .order_by('customer__order')
    )

    info = []

    # 勤務地別を追加
    _append_place_info(staff_records, customer_records, work_date, info)
    # 勤務地なしを追加
    _append_no_place_info(staff_records, customer_records, info)
    # 在宅を追加
    _append_home_info(customer_records, info)
    # 休みを追加
    _append_off_info(staff_records, customer_records, info)
    # 未設定を追加
    _append_unregistered_info(work_date, info)

    return info

def _append_place_info(staff_records, customer_records, work_date, info):
    places = PlaceModel.objects.all()

    for place in places:
        staff_list = _build_member_list_by_place(
            staff_records,
            place=place,
            get_member=lambda rcd: rcd.staff,
            session_model=StaffSessionRecordModel,
            current_status_choices=staff_current_status_choices()
        )
        customer_list = _build_member_list_by_place(
            customer_records,
            place=place,
            get_member=lambda rcd: rcd.customer,
            session_model=CustomerSessionRecordModel,
            current_status_choices=customer_current_status_choices(),
            extra_lines_builder=_build_customer_extra_lines,
        ) 
        remarks = _build_remarks(place, work_date)

        info.append({
            'place_id': place.id,
            'place_name': place.name,
            'color': "table-warning",
            'staff_list':staff_list,
            'customer_list':customer_list,
            'remarks': remarks,
        })  

def _append_unregistered_info(work_date, info):
    # その日のレコードに存在する staff / customer のID
    staff_record_ids = set(
        StaffRecordModel.objects
        .filter(work_date=work_date)
        .values_list('staff_id', flat=True)
    )

    customer_record_ids = set(
        CustomerRecordModel.objects
        .filter(work_date=work_date)
        .values_list('customer_id', flat=True)
    )

    # StaffRecord が存在しない staff
    staff_list = []
    for staff in StaffModel.objects.active_on(work_date).exclude(id__in=staff_record_ids):
        staff_list.append({
            'id': staff.id,
            'name': {
                'text': staff.name,
                'changed': False,
            },
            'remarks': {
                'text': '',
                'changed': False,
            },
            'change_history': [],
        })

    # CustomerRecord が存在しない customer
    customer_list = []
    for customer in CustomerModel.objects.active_on(work_date).exclude(id__in=customer_record_ids):
        customer_list.append({
            'id': customer.id,
            'name': {
                'text': customer.name,
                'changed': False,
            },
            'remarks': {
                'text': '',
                'changed': False,
            },
            'change_history': [],
        })

    if not staff_list and not customer_list:
        return

    info.append({
        'place_id': -99,
        'place_name': "未設定",
        'color': "table-light",
        'staff_list': staff_list,
        'customer_list': customer_list,
        'remarks': "",
    })

def _has_any_place_session(rcd, session_model):
    """
    1つでも place が設定されたセッションがあるか
    """
    return session_model.objects.filter(
        record=rcd,
        place__isnull=False,
    ).exists()

def _build_member_list_without_place(
    records,
    *,
    get_member,
    session_model,
    work_status,
):
    result = []

    for rcd in records:
        member = get_member(rcd)
        if not member:
            continue

        name = {
            'text': member.name,
            'changed': rcd.is_work_status_changed_today
        }

        remarks = {
            'text':rcd.remarks,
            'changed':rcd.is_remarks_changed_today
        }

        # 出勤/通所だけれども場所が1つも設定されていない
        if rcd.work_status == work_status:
            if not _has_any_place_session(rcd, session_model):
                result.append({
                    'id': member.id,
                    'name': name,
                    'remarks':remarks,
                    'change_history':rcd.change_history,
                })

    return result

def _append_no_place_info(
    staff_records,
    customer_records,
    info,
):
    staff_list = _build_member_list_without_place(
        staff_records,
        get_member=lambda rcd: rcd.staff,
        session_model=StaffSessionRecordModel,
        work_status=StaffWorkStatusEnum.ON,
    )

    customer_list = _build_member_list_without_place(
        customer_records,
        get_member=lambda rcd: rcd.customer,
        session_model=CustomerSessionRecordModel,
        work_status=CustomerWorkStatusEnum.OFFICE,
    )

    if not staff_list and not customer_list:
        return  # 空なら追加しない

    info.append({
        'place_id': -1,
        'place_name': "場所未設定",
        'color': "table-secondary",
        'staff_list':staff_list,
        'customer_list':customer_list,
        'remarks': "",
    })   

def _append_home_info(customer_records, info):
    _append_status_info(
            info=info,
            place_id=-2,
            place_name="在宅",
            color="table-success",
            customer_records=customer_records,
            customer_work_status=CustomerWorkStatusEnum.HOME,
        )

def _append_off_info(staff_records, customer_records, info):
    _append_status_info(
        info=info,
        place_id=-3,
        place_name="休み",
        color="table-danger",
        staff_records=staff_records,
        staff_work_status=[
            StaffWorkStatusEnum.OFF,
            StaffWorkStatusEnum.OFF_WITH_PAY,
        ],
        customer_records=customer_records,
        customer_work_status=CustomerWorkStatusEnum.OFF,
    )   

def _append_status_info(
    *,
    info,
    place_id,
    place_name,
    color,
    staff_records=None,
    customer_records=None,
    staff_work_status=None,
    customer_work_status=None,
):
    staff_list = []
    customer_list = []

    if staff_records is not None and staff_work_status is not None:
        staff_list = _build_member_list_by_work_status(
            staff_records,
            get_member=lambda rcd: rcd.staff,
            work_status=staff_work_status,
        )

    if customer_records is not None and customer_work_status is not None:
        customer_list = _build_member_list_by_work_status(
            customer_records,
            get_member=lambda rcd: rcd.customer,
            work_status=customer_work_status,
        )

    info.append({
        'place_id': place_id,
        'place_name': place_name,
        'color': color,
        'staff_list':staff_list,
        'customer_list':customer_list,
        'remarks': "",
    })


def _build_member_list_by_work_status(
    records,
    *,
    get_member,
    work_status,
):
    # 複数対応
    if work_status is None:
        work_status_set = None
    elif isinstance(work_status, (list, tuple, set)):
        work_status_set = set(work_status)
    else:
        work_status_set = {work_status}

    result = []

    for rcd in records:
        member = get_member(rcd)
        if not member:
            continue

        if work_status_set is not None and rcd.work_status in work_status_set:
            name_text = member.name
            if hasattr(rcd, 'work_status') and rcd.work_status == StaffWorkStatusEnum.OFF_WITH_PAY:
                name_text += "(有給)"

            name = {
                'text':name_text,
                'changed':rcd.is_work_status_changed_today
            }

            remarks = {
                'text':rcd.remarks,
                'changed':rcd.is_remarks_changed_today
            }

            result.append({
                'id': member.id,
                'name': name,
                'remarks':remarks,
                'change_history':rcd.change_history,
            })

    return result

def _build_member_list_by_place(
    records,
    *,
    place,
    get_member,
    session_model,
    current_status_choices,
    extra_lines_builder=None,
):
    result = []

    for rcd in records:
        member = get_member(rcd)
        if not member:
            continue

        sessions = (
            session_model.objects
            .filter(record=rcd, place=place)
            .order_by('session_no')
        )

        if not sessions.exists():
            continue

        
        name = {
            'text':member.name,
            'changed':rcd.is_work_status_changed_today
        }

        record_time = _time_text(rcd.clock_in_time, rcd.clock_out_time)

        scheduled_time_list = []
        scheduled_time_changed = False

        for s in sessions:

            name['changed'] = s.is_place_changed_today

            if s.start_time or s.end_time:
                scheduled_time_list.append(_time_text(s.start_time, s.end_time))
                if s.is_time_changed_today:
                    scheduled_time_changed = True

        scheduled_time = {
            'text':" ".join(scheduled_time_list),
            'changed':scheduled_time_changed
        }

        transport = {
            'text':"",
            'changed':False
        }
        if extra_lines_builder:
            transport = extra_lines_builder(rcd)

        remarks = {
            'text':rcd.remarks,
            'changed':rcd.is_remarks_changed_today
        }

        current_status = rcd.current_status

        status_buttons_modal = _build_status_buttons_modal(
            current_status_choices,
            current_status,
        )

        result.append({
            'id': member.id,
            'name': name,
            'remarks':remarks,
            'scheduled_time':scheduled_time,
            'record_time':record_time,
            'transport':transport,
            'current_status': current_status,
            'current_status_text': dict(current_status_choices).get(current_status),
            'current_status_btn_class': _status_btn_class(current_status),
            'status_buttons_modal':status_buttons_modal,
            'change_history': rcd.change_history,
        })

    return result

def staff_current_status_choices():
    return [
        (CurrentStatusEnum.BEFORE, "出勤前"),
        (CurrentStatusEnum.WORKING, "勤務中"),
        (CurrentStatusEnum.FINISHED, "退勤済"),
    ]

def customer_current_status_choices():
    return [
        (CurrentStatusEnum.BEFORE, "通所前"),
        (CurrentStatusEnum.WORKING, "勤務中"),
        (CurrentStatusEnum.FINISHED, "退勤済"),
        (CurrentStatusEnum.HOME, "在宅"),
        (CurrentStatusEnum.ABSENT, "休み"),
    ]

def _status_btn_class(status):
    return {
        CurrentStatusEnum.BEFORE:   "btn-success",
        CurrentStatusEnum.WORKING:  "btn-primary",
        CurrentStatusEnum.FINISHED: "btn-secondary",
        CurrentStatusEnum.HOME:     "btn-success",
        CurrentStatusEnum.ABSENT:   "btn-danger",

    }.get(status, "btn-outline-secondary")

def _build_status_buttons_modal(current_status_choices, current_status):
    buttons = []
    for value, label in current_status_choices:
        base_class = _status_btn_class(value)

        if value != current_status:
            base_class = base_class.replace("btn-", "btn-outline-")

        buttons.append({
            "value": value,
            "label": label,
            "btn_class": base_class,
        })

    return buttons

def _build_customer_extra_lines(rcd):

    text = ""
    changed = False

    for t_type in TransportTypeEnum:
        transport = TransportRecordModel.objects.filter(
            record=rcd,
            transport_type=t_type
        ).first()

        if not transport:
            continue

        label = t_type.label
        text += f"[{label}] {transport.get_transport_means_display() or ''}"

        if transport.transport_means == TransportMeansEnum.TRANSFER:
            if transport.staff:
                text += f" {transport.staff}"
            if transport.place:
                text += f" {transport.place}"
            if transport.remarks:
                text += f" {transport.remarks}"

        text += " "
        if transport.is_changed_today:
            changed = True 

    return {
        'text': text,
        'changed': changed,        
    }
    
def _build_remarks(place=None, work_date=None):
    if not place:
        return ""

    place_remarks = PlaceRemarksModel.objects.filter(place=place, work_date=work_date).first()
    if place_remarks:
        return place_remarks.remarks or ""
    else:
        return ""

def _build_transport_table_rows(work_date):
    transports = (
        TransportRecordModel.objects
        .filter(record__work_date=work_date, transport_means=TransportMeansEnum.TRANSFER)
        .select_related('staff', 'customer')
        .order_by('staff__order', 'customer__order')
    )

    rows = {}

    for t in transports:
        staff_id = t.staff_id

        if staff_id not in rows:
            rows[staff_id] = {
                'staff': t.staff,
                'morning_list': [],
                'return_list': [],
            }

        text = _format_transport(t)

        if t.transport_type == TransportTypeEnum.MORNING:
            rows[staff_id]['morning_list'].append(text)

        elif t.transport_type == TransportTypeEnum.RETURN:
            rows[staff_id]['return_list'].append(text)

    # 表示用文字列に変換
    for row in rows.values():
        row['morning_text'] = '<br>'.join(row['morning_list']) or 'ー'
        row['return_text'] = '<br>'.join(row['return_list']) or 'ー'

    return rows.values()

def _format_transport(t):
    parts = [
        t.customer.name,
        t.place or '',
        t.remarks,
    ]
    return ' '.join(p for p in parts if p)

def notice_save(request, work_date):
    
    day, _ = DayModel.objects.get_or_create(work_date=work_date)

    notice_form = DayForm(request.POST, instance=day)
    if notice_form.is_valid():
        notice_form.save()

    return redirect('info', work_date)

def create_records_view(request, work_date):
    work_date = date.fromisoformat(work_date)
    if is_office_holiday(work_date):
        # 事業所休日は全員休みで作成する
        create_records_off_day(request.user.last_name, work_date)
    else:
        create_records_by_pattern(request.user.last_name, work_date)
    return redirect('info', work_date)  

def create_records_off_day_view(request, work_date):
    work_date = date.fromisoformat(work_date)
    create_records_off_day(request.user.last_name, work_date)
    return redirect('info', work_date)   

def current_status_edit(request, member_id, work_date):
    _update_session_current_status(
        request,
        member_type=request.POST["member_type"],
        member_id=member_id,
        work_date=work_date,
        prev_status=int(request.POST["prev_status"]),
        new_status=int(request.POST["current_status"]),
    )
    return redirect('info', work_date=work_date)

def _customer_extra_context(record):
    return {
        'morning_transport_form': _build_transport_form(
            record,
            TransportTypeEnum.MORNING,
            prefix=_transport_prefix(TransportTypeEnum.MORNING),
            form_class=TransportRecordForm,
            is_record=True
        ),
        'return_transport_form': _build_transport_form(
            record,
            TransportTypeEnum.RETURN,
            prefix=_transport_prefix(TransportTypeEnum.RETURN),
            form_class=TransportRecordForm,
            is_record=True
        ),
    }

def _record_edit_common(
    request,
    *,
    member_id,
    work_date,
    member_model,
    record_model,
    record_form_class,
    session_model,
    session_form_class,
    template_name,
    form_action_name,
    member_field,            # 'staff' or 'customer'
    extra_context_builder=None,
):
    member = get_object_or_404(member_model, pk=member_id)

    record = record_model.objects.filter(
        **{
            member_field: member,
            'work_date': work_date,
        }
    ).first()

    is_new_record = False

    # 無ければ仮オブジェクト（休み）
    if record is None:
        if member_field == 'staff':
            work_status = StaffWorkStatusEnum.OFF
        else:
            work_status = CustomerWorkStatusEnum.OFF
    
        record = record_model(
            **{
                member_field: member,
                'work_date': work_date,
                'work_status': work_status,
            }
        )

        is_new_record = True

    record_form = record_form_class(instance=record)

    if is_new_record:
        existing_sessions = []
    else:
        existing_sessions = list(
            session_model.objects
            .filter(record=record)
            .order_by('session_no')
        )

    session_forms = _build_session_forms(
        existing_sessions,
        form_class=session_form_class,
        prefix_func=lambda i: _session_index_prefix(i)
    )

    form_action = reverse(
        form_action_name,
        kwargs={
            f'{member_field}_id': member_id,
            'work_date': work_date,
        }
    )

    context = {
        f'{member_field}_id': member_id,
        f'{member_field}_name': member.name,
        'work_date': work_date,
        'record_form': record_form,
        'session_forms': session_forms,
        'transfer_value': TransportMeansEnum.TRANSFER,
        'form_action': form_action,
    }

    if extra_context_builder:
        context.update(extra_context_builder(record))

    return render(request, template_name, context)



#################################################
# 情報画面のスタッフの編集ボタンを押したときの処理
# スタッフ実績の編集画面を表示する
################################################
def staff_record_edit(request, staff_id, work_date):

    return _record_edit_common(
            request,
            member_id=staff_id,
            work_date=work_date,
            member_model=StaffModel,
            record_model=StaffRecordModel,
            record_form_class=StaffRecordForm,
            session_model=StaffSessionRecordModel,
            session_form_class=StaffSessionRecordForm,
            template_name='app/staff_record_edit.html',
            form_action_name=staff_record_save,
            member_field='staff',
        )
       
#################################################
# 情報画面の利用者の編集ボタンを押したときの処理
# 利用者実績の編集画面を表示する
################################################
def customer_record_edit(request, customer_id, work_date):
    return _record_edit_common(
            request,
            member_id=customer_id,
            work_date=work_date,
            member_model=CustomerModel,
            record_model=CustomerRecordModel,
            record_form_class=CustomerRecordForm,
            session_model=CustomerSessionRecordModel,
            session_form_class=CustomerSessionRecordForm,
            template_name='app/customer_record_edit.html',
            form_action_name=customer_record_save,
            member_field='customer',
            extra_context_builder=_customer_extra_context,
        )

def _build_session_forms(existing_sessions, form_class, prefix_func):
    session_forms = []

    for i in range(WORK_SESSION_COUNT):
        if i < len(existing_sessions):
            session_instance = existing_sessions[i]
        else:
            session_instance = None

        form = form_class(
            instance=session_instance,
            prefix=prefix_func(i),
            initial={'session_no': i + 1} if session_instance is None else None
        )

        session_forms.append(form)

    return session_forms

#################################################
# スタッフ実績画面でボタン(保存/キャンセル)を
# 押したときの処理
################################################
def staff_record_save(request, staff_id, work_date): 
    return _record_save_common(
        request,
        member_id=staff_id,
        work_date=work_date,
        member_model=StaffModel,
        record_model=StaffRecordModel,
        record_form_class=StaffRecordForm,
        session_form_class=StaffSessionRecordForm,
        session_model=StaffSessionRecordModel,
        member_field='staff',
        pattern_model=StaffPatternModel,
        pattern_session_model=StaffSessionPatternModel,
    )    

#################################################
# 利用者実績画面でボタン(保存/キャンセル)を
# 押したときの処理
################################################
def customer_record_save(request, customer_id, work_date):   
    return _record_save_common(
        request,
        member_id=customer_id,
        work_date=work_date,
        member_model=CustomerModel,
        record_model=CustomerRecordModel,
        record_form_class=CustomerRecordForm,
        session_form_class=CustomerSessionRecordForm,
        session_model=CustomerSessionRecordModel,
        member_field='customer',
        extra_save_func=_customer_record_extra_save,
        pattern_model=CustomerPatternModel,
        pattern_session_model=CustomerSessionPatternModel,
        reflect_extra_func=_reflect_customer_transport_pattern,
    )

def _record_save_common(
    request,
    *,
    member_id,
    work_date,
    member_model,
    record_model,
    record_form_class,
    session_form_class,
    session_model,
    member_field,           # 'staff' or 'customer'
    extra_save_func=None,   # 送迎など
    pattern_model=None,  
    pattern_session_model=None, 
    reflect_extra_func=None, 
    ):
    assert request.method == 'POST'

    if request.POST.get('action') != 'save':
        return redirect('info', work_date)

    member = get_object_or_404(member_model, pk=member_id)

    # 既存レコードを取得
    record = record_model.objects.filter(
        **{
            member_field: member,
            'work_date': work_date,
        }
    ).first()

    if record is None:
        record = record_model(
            **{
                member_field: member,
                'work_date': work_date,
            }
        )

    change_text = ""
    
    record_form = record_form_class(request.POST)

    if not record_form.is_valid():
        # 通常はここに来ない想定（来るならエラーハンドリング）
        return redirect('info', work_date)        

    # 変更履歴に基本情報だけを保存するかどうかのフラグ
    change_history_only_basic = False

    # 基本情報を更新
    for field, value in record_form.cleaned_data.items():
        prev_work_status = record.work_status
        prev_remarks = record.remarks
        setattr(record, field, value)
        new_work_status = record.work_status
        new_remarks = record.remarks
        if record.is_work_status_changed_today == False:
            record.is_work_status_changed_today = _is_changed_today(prev_work_status, new_work_status, work_date)
        if record.is_remarks_changed_today == False:
            record.is_remarks_changed_today = _is_changed_today(prev_remarks, new_remarks, work_date)      
        record.save()

        if prev_work_status != new_work_status:

            if member_field == 'staff':
                prev_work_status_text = StaffWorkStatusEnum(prev_work_status).label
                new_work_status_text = StaffWorkStatusEnum(new_work_status).label
            else:
                prev_work_status_text = CustomerWorkStatusEnum(prev_work_status).label
                new_work_status_text = CustomerWorkStatusEnum(new_work_status).label

            change_text += "["+_get_change_text(prev_work_status_text,new_work_status_text)+"]"

            # 在宅・休みへの変更チェック
            if new_work_status in (
                StaffWorkStatusEnum.OFF, 
                CustomerWorkStatusEnum.HOME,
                CustomerWorkStatusEnum.OFF
            ):
                change_history_only_basic = True

        if prev_remarks != new_remarks:    
            change_text += "["+_get_change_text(prev_remarks,new_remarks)+"]"

    # 勤務セッション保存
    for i in range(WORK_SESSION_COUNT):

        session_form = session_form_class(
            request.POST,
            prefix=_session_index_prefix(i)
        )

        if not session_form.is_valid():
            continue

        cd = session_form.cleaned_data
        session_no = i + 1

        # 既存セッション取得
        session, _ = session_model.objects.get_or_create(
            record=record,
            session_no=session_no,
        )

        prev_place = session.place
        prev_start_time = session.start_time
        prev_end_time = session.end_time

        new_place = cd['place']
        new_start_time = cd['start_time']
        new_end_time = cd['end_time']

        session.place = new_place
        session.start_time = new_start_time
        session.end_time = new_end_time

        if session.is_place_changed_today == False:
            session.is_place_changed_today = _is_changed_today(prev_place, new_place, work_date)

        if session.is_time_changed_today == False: 
            session.is_time_changed_today = _is_changed_today(
                [prev_start_time, prev_end_time], 
                [new_start_time, new_end_time],
                work_date)

        session.save()

        # 変更履歴
        is_session_changed = _is_changed(
            [prev_place, prev_start_time, prev_end_time],
            [new_place, new_start_time, new_end_time]
        )
        if is_session_changed and change_history_only_basic == False:
            prev_text = _build_session_text(prev_place, prev_start_time, prev_end_time)

            new_text = _build_session_text(new_place, new_start_time, new_end_time)     
            
            change_text += "["+_get_change_text(prev_text,new_text)+"]"

    # 追加保存（送迎など）
    if extra_save_func:
        extra_change_text = extra_save_func(request, record)
        if extra_change_text and change_history_only_basic == False:
            change_text += extra_change_text

     # パターン登録への反映
    if request.POST.get('reflect_pattern') and pattern_model and pattern_session_model:
        weekday_value = _weekday_value_from_workdate(work_date)

        pattern_model.objects.update_or_create(
            **{member_field: member, 'weekday': weekday_value},
            defaults={
                'work_status': record.work_status,
                'remarks': record.remarks,
            }
        )

        for i in range(WORK_SESSION_COUNT):
            session_no = i + 1
            session = session_model.objects.filter(
                record=record, session_no=session_no
            ).first()

            pattern_session_model.objects.update_or_create(
                **{member_field: member, 'weekday': weekday_value, 'session_no': session_no},
                defaults={
                    'place': session.place if session else None,
                    'start_time': session.start_time if session else None,
                    'end_time': session.end_time if session else None,
                }
            )

        # ↓ 追加：Customerの送迎パターン反映
        if reflect_extra_func:
            reflect_extra_func(member, weekday_value, record)

    if change_text: 
        save_change_history(
            request.user.last_name,
            record=record,
            content_text=change_text,
        )

    return redirect('info', work_date)

def _weekday_value_from_workdate(work_date):
    if isinstance(work_date, str):
        work_date = date.fromisoformat(work_date)
    return work_date.weekday() + 1  # Python: 月=0 → WeekdayEnum: 月=1

def _reflect_customer_transport_pattern(customer, weekday_value, record):
    for t_type in TransportTypeEnum:
        transport = TransportRecordModel.objects.filter(
            record=record,
            transport_type=t_type,
        ).first()

        TransportPatternModel.objects.update_or_create(
            customer=customer,
            weekday=weekday_value,
            transport_type=t_type,
            defaults={
                'transport_means': transport.transport_means if transport else None,
                'place': transport.place if transport else '',
                'staff': transport.staff if transport else None,
                'remarks': transport.remarks if transport else '',
            }
        )

def _build_session_text(place, start_time, end_time):
    text_list = []

    if place:
        text_list.append(place.name)
        text_list.append(_time_text(start_time, end_time))

    return " ".join(text_list)

def _time_text(start_time, end_time):

    if not start_time and not end_time:
        return ""

    start_text = f"{start_time.strftime('%H:%M')}" if start_time else ''
    end_text = f"{end_time.strftime('%H:%M')}" if end_time else ''    

    return f"{start_text}～{end_text}"

def _customer_record_extra_save(request, record):

    change_text_list = []

    # 朝の送迎
    morning_change_text = _save_transport_record(
        request, record, TransportTypeEnum.MORNING
    )
    if morning_change_text:
        change_text_list.append("(朝)" + morning_change_text)

    # 帰りの送迎
    return_change_text = _save_transport_record(
        request, record, TransportTypeEnum.RETURN
    )
    if return_change_text:
        change_text_list.append("(帰り)" + return_change_text)

    change_text = "/".join(change_text_list)

    if change_text:
        change_text = "[" + change_text + "]"

    return change_text

def _save_transport_record(request, record, transport_type):

    form = TransportRecordForm(
        request.POST,
        transport_type=transport_type,
        prefix=_transport_prefix(transport_type)
    )

    if not form.is_valid():
        print(form.errors)
        return None

    cd = form.cleaned_data

    # 既存レコード取得（なければ 作成）
    transport, _ = TransportRecordModel.objects.get_or_create(
        customer=record.customer,
        record=record,
        transport_type=transport_type,
    )
    
    prev_transport_means = transport.transport_means
    prev_place = transport.place
    prev_staff = transport.staff
    prev_remarks = transport.remarks

    new_transport_means = cd['transport_means']
    new_place = cd['place']
    new_staff = cd['staff']
    new_remarks = cd['remarks']

    transport.transport_means = new_transport_means
    transport.place = new_place
    transport.staff = new_staff
    transport.remarks = new_remarks

    if transport.is_changed_today == False: # Trueの場合は何もしない
        transport.is_changed_today = _is_changed_today(
        [prev_transport_means, prev_place, prev_staff, prev_remarks],
        [new_transport_means, new_place, new_staff, new_remarks],
        record.work_date
    )

    transport.save()

    # 変更履歴の内容文字列作成
    is_changed = _is_changed(
        [prev_transport_means, prev_place, prev_staff, prev_remarks],
        [new_transport_means, new_place, new_staff, new_remarks]
    )
    if is_changed == False:
        return ""
    
    # 交通手段は必ず記録
    prev_text_list = []
    new_text_list = []
    prev_text_list.append(TransportMeansEnum(prev_transport_means).label if prev_transport_means else "")
    new_text_list.append(TransportMeansEnum(new_transport_means).label if new_transport_means else "")    
        
    # 交通手段以外は送迎のときのみ記録
    if new_transport_means == TransportMeansEnum.TRANSFER:
        prev_text_list.append(prev_place)
        prev_text_list.append(prev_staff.name if prev_staff else "")
        prev_text_list.append(prev_remarks)

        new_text_list.append(new_place)
        new_text_list.append(new_staff.name if new_staff else "")
        new_text_list.append(new_remarks)

    prev_text = " ".join(prev_text_list)
    new_text = " ".join(new_text_list)

    return _get_change_text(prev_text, new_text)

def _get_change_text(prev, new):
    prev_text = prev if prev else "未設定"
    new_text = new if new else "未設定"

    return f"{prev_text}→{new_text}"

def place_remarks_edit(request, place_id, work_date):

    place = PlaceModel.objects.get(pk=place_id)

    place_remarks, _ = PlaceRemarksModel.objects.get_or_create(
        place=place, 
        work_date=work_date,
    )

    form = PlaceRemarksForm(instance=place_remarks)

    return render(
        request, 
        'app/place_remarks_edit.html',
        {
            'form':form,
            'place':place,
            'work_date':work_date,
            'place_remarks': place_remarks,
        })

def place_remarks_save(request, place_id, work_date):
    assert request.method == 'POST'    

    action = request.POST.get('action')

    if action == 'save':
        place = get_object_or_404(PlaceModel, pk=place_id)

        place_remarks, _ = PlaceRemarksModel.objects.get_or_create(
            place=place,
            work_date=work_date,
            defaults={'remarks': ''}
        )

        form = PlaceRemarksForm(request.POST, instance=place_remarks)
            
        if form.is_valid():
            place_remarks.save()

    return redirect('info', work_date=work_date)

def _list_dispatch(request, kind):
    assert request.method == 'POST'

    create = request.POST.get('create')
    up = request.POST.get('up')
    down = request.POST.get('down')
    edit = request.POST.get('edit')
    
    create_url = f'{kind}_create'
    list_url   = f'{kind}_list'
    edit_url   = f'{kind}_edit'
    id_field = f'{kind}_id'

    if create:
        return redirect(create_url)
    elif up:
        MOVE_UP_FUNCS[kind](up)
        return redirect(list_url)
    elif down:
        MOVE_DOWN_FUNCS[kind](down)
        return redirect(list_url)
    elif edit:
        return redirect(edit_url, **{id_field: edit})
    return redirect(list_url)    

def staff_list_dispatch(request):
    return _list_dispatch(request, kind='staff') 

def staff_list(request):
    staffs = StaffModel.objects.all().order_by('order')
    return render(request, 'app/staff_list.html',{'staffs':staffs})

def _move_order_up(model, pk):
    obj = get_object_or_404(model, pk=pk)

    prev_obj = model.objects.filter(
        order__lt=obj.order
    ).order_by('-order').first()

    if not prev_obj:
        return

    obj.order, prev_obj.order = prev_obj.order, obj.order
    obj.save()
    prev_obj.save()

def _move_order_down(model, pk):
    obj = get_object_or_404(model, pk=pk)

    next_obj = model.objects.filter(
        order__gt=obj.order
    ).order_by('order').first()

    if not next_obj:
        return

    obj.order, next_obj.order = next_obj.order, obj.order
    obj.save()
    next_obj.save()

def staff_create(request):
    return _create_or_edit_staff(request)

def staff_edit(request,staff_id):
    return _create_or_edit_staff(request, staff_id)

def _create_or_edit_common(
    *,
    request,
    owner_id,
    owner_model,
    owner_form_class,
    build_patterns_kwargs,
    save_url_name,
    id_kwarg_name,
    template_name,
    context_name,
):
    owner = (
        get_object_or_404(owner_model, id=owner_id)
        if owner_id else owner_model()
    )

    form = owner_form_class(instance=owner)

    day_patterns = _build_patterns(
        owner=owner,
        **build_patterns_kwargs
    )

    owner_id_value = owner.id if owner.pk else 0

    form_action = reverse(
        save_url_name,
        kwargs={id_kwarg_name: owner_id_value}
    )

    return render(request, template_name, {
        context_name: form,
        'day_patterns': day_patterns,
        id_kwarg_name: owner_id_value,
        'form_action': form_action,
        'transfer_value': TransportMeansEnum.TRANSFER,
        'weekday_choices':WeekdayEnum.choices,
    })


def _create_or_edit_staff(request, staff_id=None):
    return _create_or_edit_common(
        request=request,
        owner_id=staff_id,
        owner_model=StaffModel,
        owner_form_class=StaffForm,
        build_patterns_kwargs=dict(
            work_status_pattern_model=StaffPatternModel,
            work_status_pattern_form=StaffPatternForm,
            session_pattern_model=StaffSessionPatternModel,
            session_form_class=StaffSessionPatternForm,
            owner_field='staff',
        ),
        save_url_name='staff_save',
        id_kwarg_name='staff_id',
        template_name='app/staff_edit.html',
        context_name='staff_form',
    )

def _build_patterns(
    *,
    owner,
    work_status_pattern_model,
    work_status_pattern_form,
    session_pattern_model,
    session_form_class,
    owner_field,
    extra_builder=None,
):
    day_patterns = []

    for day in WeekdayEnum:
        # 勤務ステータス
        work_status_form = _build_work_status(
            owner=owner,
            day_value=day.value,
            pattern_model=work_status_pattern_model,
            owner_field=owner_field,
            form_class=work_status_pattern_form,
        )

        # セッション
        if owner.pk:
            existing_sessions = list(
                session_pattern_model.objects.filter(
                    **{owner_field: owner, 'weekday': day.value}
                ).order_by('session_no')
            )
        else:
            existing_sessions = [None] * WORK_SESSION_COUNT

        session_forms = _build_session_forms(
            existing_sessions,
            form_class=session_form_class,
            prefix_func=lambda i, dv=day.value: _session_prefix(dv, i)
        )

        pattern = {
            'value': day.value,
            'label': day.label,
            'work_status_form': work_status_form,
            'session_forms': session_forms,
        }

        # customer 専用（送迎など）
        if extra_builder:
            pattern.update(extra_builder(owner, day.value))

        day_patterns.append(pattern)

    return day_patterns

def _build_customer_extra(customer, day_value):
    return {
        'morning_transport_form': _build_transport_form(
            customer,
            TransportTypeEnum.MORNING,
            prefix=_transport_day_prefix(day_value, TransportTypeEnum.MORNING),
            form_class=TransportPatternForm,
            is_record=False,
            day_value=day_value
        ),
        'return_transport_form': _build_transport_form(
            customer,
            TransportTypeEnum.RETURN,
            prefix=_transport_day_prefix(day_value, TransportTypeEnum.RETURN),
            form_class=TransportPatternForm,
            is_record=False,
            day_value=day_value
        ),
    }

def _build_work_status(
    *,
    owner,              # customer or staff の instance
    day_value,
    pattern_model,      # WorkStatusPatternModel
    owner_field,        # 'customer' or 'staff'
    form_class
):
    if owner.pk:
        instance = pattern_model.objects.filter(
            **{owner_field: owner, 'weekday': day_value}
        ).first()
    else:
        instance = None

    return form_class(
        instance=instance,
        prefix=_day_prefix(day_value),
        initial={'weekday': day_value}
    )

def _save_common(
    *,
    request,
    owner_id,
    owner_model,
    owner_form_class,
    work_status_form_class,
    work_status_model,
    session_form_class,
    session_model,
    owner_field,
    list_redirect_name,
    extra_save=None,
):
    assert request.method == 'POST'

    action = request.POST.get('action')

    if action != 'save':
        return redirect(list_redirect_name)

    # ---- owner 保存 ----
    if owner_id == 0:
        owner = None
        form = owner_form_class(request.POST)
    else:
        owner = owner_model.objects.filter(pk=owner_id).first()
        form = owner_form_class(request.POST, instance=owner)

    if not form.is_valid():
        # エラー時は元のページに飛ばした方が本当はいい
        # if customer_id == 0: #新規作成
        #     customer = None
        #     customer_form = CustomerForm(request.POST) 
        #     template_name = 'customer_create'
        # else:
        #     customer = CustomerModel.objects.filter(pk=customer_id).first()
        #     customer_form = CustomerForm(request.POST, instance=customer) 
        #     template_name = 'edit_customer'    

        # if not customer_form.is_valid():
        #     return render(
        #         request,
        #         template_name,
        #         {'form': customer_form, 'customer_id': customer_id}
        #     )
        return redirect(list_redirect_name)

    with transaction.atomic():
        owner = form.save()

        for day in WeekdayEnum:
            # ---- 勤務ステータス ----
            ws_form = work_status_form_class(
                request.POST,
                prefix=_day_prefix(day.value)
            )

            if ws_form.is_valid():
                ws_cd = ws_form.cleaned_data
                work_status_model.objects.update_or_create(
                    **{
                        owner_field: owner,
                        'weekday': day.value,
                    },
                    defaults={
                        'work_status': ws_cd['work_status'],
                        'remarks':ws_cd['remarks']
                    }
                )

            # ---- 勤務セッション ----
            for i in range(WORK_SESSION_COUNT):
                session_form = session_form_class(
                    request.POST,
                    prefix=_session_prefix(day.value, i)
                )

                if not session_form.is_valid():
                    continue

                sf_cd = session_form.cleaned_data

                session_model.objects.update_or_create(
                    **{
                        owner_field: owner,
                        'weekday': day.value,
                        'session_no': i + 1,
                    },
                    defaults={
                        'place': sf_cd['place'],
                        'start_time': sf_cd['start_time'],
                        'end_time': sf_cd['end_time'],
                    }
                )
            # ---------- customer 固有処理 ----------
            if extra_save:
                extra_save(
                    request=request,
                    owner=owner,
                    day_value=day.value
                )

    return redirect(list_redirect_name)

def _customer_extra_save(*, request, owner, day_value):
    # 朝
    _save_transport_pattern(
        request,
        customer=owner,
        day_value=day_value,
        transport_type=TransportTypeEnum.MORNING,
    )

    # 帰り
    _save_transport_pattern(
        request,
        customer=owner,
        day_value=day_value,
        transport_type=TransportTypeEnum.RETURN,
    )    

def staff_save(request, staff_id):
    return _save_common(
        request=request,
        owner_id=staff_id,
        owner_model=StaffModel,
        owner_form_class=StaffForm,
        work_status_form_class=StaffPatternForm,
        work_status_model=StaffPatternModel,
        session_form_class=StaffSessionPatternForm,
        session_model=StaffSessionPatternModel,
        owner_field='staff',
        list_redirect_name='staff_list',
    )

def customer_list_dispatch(request):
    return _list_dispatch(request, kind='customer')

def customer_list(request):
    customers = CustomerModel.objects.all().order_by('order')
    return render(request, 'app/customer_list.html', { 'customers':customers, })

def customer_create(request):
    return _create_or_edit_customer(request)

def customer_edit(request, customer_id):
    return _create_or_edit_customer(request, customer_id)

def _create_or_edit_customer(request, customer_id=None):
    return _create_or_edit_common(
        request=request,
        owner_id=customer_id,
        owner_model=CustomerModel,
        owner_form_class=CustomerForm,
        build_patterns_kwargs=dict(
            work_status_pattern_model=CustomerPatternModel,
            work_status_pattern_form=CustomerPatternForm,
            session_pattern_model=CustomerSessionPatternModel,
            session_form_class=CustomerSessionPatternForm,
            owner_field='customer',
            extra_builder=_build_customer_extra,
        ),
        save_url_name='customer_save',
        id_kwarg_name='customer_id',
        template_name='app/customer_edit.html',
        context_name='customer_form',
    )




    
def _day_prefix(day_value):
    return f'day{day_value}'

def _session_index_prefix(index):
    return f'session{index+1}'

def _session_prefix(day_value, index):
    return f'{_day_prefix(day_value)}_{_session_index_prefix(index)}'

def _transport_prefix(transport_type):
    if transport_type == TransportTypeEnum.MORNING:
        return 'morning'
    else:
        return 'return'

def _transport_day_prefix(day_value, transport_type):
    return f'{_day_prefix(day_value)}_{_transport_prefix(transport_type)}'

def _build_transport_form(obj, transport_type, prefix, form_class, *, is_record=False, day_value=None):

    instance = None

    if obj and obj.pk:
        if is_record:
            instance = TransportRecordModel.objects.filter(
                record=obj,
                transport_type=transport_type
            ).first()
        else:
            if obj.pk is not None:
                instance = TransportPatternModel.objects.filter(
                    customer=obj,
                    weekday=day_value,
                    transport_type=transport_type
                ).first()

    return form_class(
        instance=instance,
        transport_type=transport_type,
        prefix=prefix
    )

def customer_save(request, customer_id):
    return _save_common(
        request=request,
        owner_id=customer_id,
        owner_model=CustomerModel,
        owner_form_class=CustomerForm,
        work_status_form_class=CustomerPatternForm,
        work_status_model=CustomerPatternModel,
        session_form_class=CustomerSessionPatternForm,
        session_model=CustomerSessionPatternModel,
        owner_field='customer',
        list_redirect_name='customer_list',
        extra_save=_customer_extra_save,
    )

def _save_transport_pattern(request, customer, day_value, transport_type):

    form = TransportPatternForm(
        request.POST,
        transport_type=transport_type,
        prefix=_transport_day_prefix(day_value, transport_type)
    )

    if not form.is_valid():
        print(form.errors)
        return False

    cd = form.cleaned_data

    TransportPatternModel.objects.update_or_create(
        customer=customer,
        weekday=day_value,
        transport_type=transport_type,
        defaults={
            'transport_means': cd['transport_means'],
            'place': cd['place'],
            'staff': cd['staff'],
            'remarks': cd['remarks'],
        }
    )

    return True

def sysad(request):
    calendar_form = CalendarForm(initial_date=timezone.now().date())

    sysad, _ = SysAdModel.objects.get_or_create(pk=1)
    sysad_form = SysAdForm(instance=sysad)

    today = timezone.localdate()
    holiday_form = OfficeHolidayForm(initial={'start_date': today, 'end_date': today})
    office_holidays = OfficeHolidayModel.objects.filter(date__gte=today)
    create_record_form = CreateRecordForm(initial={'start_date': today, 'end_date': today})

    return render(request,'app/sysad.html', {
            'calendar_form':calendar_form,
            'sysad_form':sysad_form,
            'holiday_form':holiday_form,
            'office_holidays':office_holidays,
            'create_record_form':create_record_form,
        })

def sysad_create_record(request):
    if request.method != 'POST':
        return redirect('sysad')

    form = CreateRecordForm(request.POST)
    if not form.is_valid():
        for error in form.non_field_errors():
            messages.error(request, error)
        if form.errors and not form.non_field_errors():
            messages.error(request, '日付を正しく入力してください。')
        return redirect('sysad')

    start_date = form.cleaned_data['start_date']
    end_date = form.cleaned_data['end_date']

    created_dates = []
    skipped_dates = []

    target_date = start_date
    while target_date <= end_date:
        has_records = (
            StaffRecordModel.objects.filter(work_date=target_date).exists()
            or CustomerRecordModel.objects.filter(work_date=target_date).exists()
        )

        # 祝日・事業所休日は全員休み、それ以外は曜日パターンで作成
        # （既にデータがある人はスキップされる）
        create_records(request.user.last_name, target_date)

        if has_records:
            skipped_dates.append(target_date)
        else:
            created_dates.append(target_date)

        target_date += datetime.timedelta(days=1)

    messages.success(request, f"{start_date}～{end_date} の勤務データを作成しました。")

    if skipped_dates:
        date_text = '、'.join(d.strftime('%m/%d') for d in skipped_dates)
        messages.info(
            request,
            f"{date_text} はすでに勤務データがあったため、データのない人の分だけ作成しました。"
        )

    return redirect('sysad')

def sysad_holiday_add(request):
    if request.method != 'POST':
        return redirect('sysad')

    form = OfficeHolidayForm(request.POST)
    if not form.is_valid():
        for error in form.non_field_errors():
            messages.error(request, error)
        if form.errors and not form.non_field_errors():
            messages.error(request, '日付を正しく入力してください。')
        return redirect('sysad')

    start_date = form.cleaned_data['start_date']
    end_date = form.cleaned_data['end_date']
    name = form.cleaned_data['name']

    added = []
    dates_with_records = []

    with transaction.atomic():
        target_date = start_date
        while target_date <= end_date:
            _, created = OfficeHolidayModel.objects.update_or_create(
                date=target_date,
                defaults={'name': name},
            )
            if created:
                added.append(target_date)

            has_records = (
                StaffRecordModel.objects.filter(work_date=target_date).exists()
                or CustomerRecordModel.objects.filter(work_date=target_date).exists()
            )
            if has_records:
                dates_with_records.append(target_date)

            target_date += datetime.timedelta(days=1)

    messages.success(
        request,
        f"{start_date}～{end_date} を事業所休日に登録しました（新規{len(added)}日）。"
    )

    if dates_with_records:
        date_text = '、'.join(d.strftime('%m/%d') for d in dates_with_records)
        messages.warning(
            request,
            f"{date_text} はすでに勤務データが作成されています。"
            "下の「勤務データの削除」で削除してから、ホーム画面で作り直してください。"
        )

    return redirect('sysad')

def sysad_holiday_delete(request):
    if request.method == 'POST':
        holiday_id = request.POST.get('holiday_id')
        holiday = OfficeHolidayModel.objects.filter(pk=holiday_id).first()
        if holiday:
            holiday.delete()
            messages.success(request, f"{holiday.date} を事業所休日から削除しました。")

    return redirect('sysad')

def sysad_update_auto_mode(request):
    sysad, _ = SysAdModel.objects.get_or_create(pk=1)

    if request.method == "POST":
        form = SysAdForm(request.POST, instance=sysad)
        if form.is_valid():
            form.save()
            messages.success(request, "更新しました")
            return redirect("sysad")

    return redirect("sysad")

def sysad_delete_record(request):
    if request.method == 'POST':
        date = request.POST.get('date')

    if not date:
        # 日付が指定されていなければ戻す
        return redirect('sysad')

    # トランザクション内でまとめて削除
    with transaction.atomic():
        # 1. 顧客セッション
        CustomerSessionRecordModel.objects.filter(record__work_date=date).delete()

        # 2. 顧客レコード
        CustomerRecordModel.objects.filter(work_date=date).delete()

        # 3. スタッフセッション
        StaffSessionRecordModel.objects.filter(record__work_date=date).delete()

        # 4. スタッフレコード
        StaffRecordModel.objects.filter(work_date=date).delete()

        # 5. 送迎記録
        TransportRecordModel.objects.filter(record__work_date=date).delete()

        # 6. 場所備考
        PlaceRemarksModel.objects.filter(work_date=date).delete()

        messages.success(request, f"{date} のデータを削除しました。")

    return redirect('sysad')

def output(request):

    today = timezone.now().date()
    first_day_of_last_month = (today.replace(day=1) - relativedelta(months=1))
    start_date = CalendarForm(initial_date=first_day_of_last_month)
    end_date = CalendarForm(initial_date=today)

    form = OutputForm()

    return render(request,'app/output.html', {
        'start_date':start_date,
        'end_date':end_date,
        'form':form
        })

def output_execute(request):
    form = OutputForm(request.POST)

    date_set = request.POST.getlist('date')
    start_date = date_set[0]
    end_date = date_set[1]

    if not form.is_valid():
        return redirect('output')

    target = form.cleaned_data['target']

    if target == 'customer':
        return _output_member_records(
        start_date=start_date,
        end_date=end_date,
        record_model=CustomerRecordModel,
        member_field='customer',
        session_related_name='customer_session_record',
        filename='customer.csv',
        include_transport=True,
    )
    elif target == 'staff':
        return _output_member_records(
        start_date=start_date,
        end_date=end_date,
        record_model=StaffRecordModel,
        member_field='staff',
        session_related_name='staff_session_record',
        filename='staff.csv',
        include_transport=False,
    )
    else:
        return redirect('output')
    
def _output_member_records(
    *,
    start_date,
    end_date,
    record_model,
    member_field,                 
    session_related_name,         
    filename,
    include_transport=False,
):
    qs = (
        record_model.objects
        .filter(work_date__range=[start_date, end_date])
        .select_related(member_field)
        .prefetch_related(session_related_name)
        .order_by(f'{member_field}__order', 'work_date')
    )

    if include_transport:
        qs = qs.prefetch_related('record_transport')

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('\ufeff')

    writer = csv.writer(response)

    # --- ヘッダ ---
    header = [
        '名前', '日付', '勤務種別',
        '勤務1(場所)', '勤務1(開始)', '勤務1(終了)',
        '勤務2(場所)', '勤務2(開始)', '勤務2(終了)',
        '勤務3(場所)', '勤務3(開始)', '勤務3(終了)',
    ]

    if include_transport:
        header.extend([
            '送迎(朝)', '送迎場所(朝)', '送迎スタッフ(朝)', '備考(朝)',
            '送迎(帰り)', '送迎場所(帰り)', '送迎スタッフ(帰り)', '備考(帰り)',
        ])

    writer.writerow(header)

    # --- 本体 ---
    for record in qs:
        row = []

        member = getattr(record, member_field)

        row.append(member.name if member else '')
        row.append(record.work_date)
        row.append(record.get_work_status_display())

        sessions = list(
            getattr(record, session_related_name)
            .all()
            .order_by('session_no')
        )

        for i in range(WORK_SESSION_COUNT):
            if i < len(sessions):
                s = sessions[i]
                row.extend([
                    str(s.place) if s.place else '',
                    s.start_time.strftime('%H:%M') if s.start_time else '',
                    s.end_time.strftime('%H:%M') if s.end_time else '',
                ])
            else:
                row.extend(['', '', ''])

        if include_transport:
            transports = {
                t.transport_type: t
                for t in record.record_transport.all()
            }

            def transport_cols(t):
                return [
                    t.get_transport_means_display(),
                    str(t.place) if t.place else '',
                    str(t.staff) if t.staff else '',
                    t.remarks,
                ]

            row.extend(
                transport_cols(transports.get(TransportTypeEnum.MORNING))
                if TransportTypeEnum.MORNING in transports else
                ['', '', '', '']
            )

            row.extend(
                transport_cols(transports.get(TransportTypeEnum.RETURN))
                if TransportTypeEnum.RETURN in transports else
                ['', '', '', '']
            )

        writer.writerow(row)

    return response

def password_change(request):
    user = request.user  # ログイン中のユーザーを取得
    if request.method == 'POST':
        form = PasswordChangeForm(user, request.POST)
        if form.is_valid():
            user = form.save()
            update_session_auth_hash(request, user)  # セッションを更新してログアウトを防ぐ
            return redirect('password_change_done')
    else:
        form = PasswordChangeForm(user)
    return render(request, 'app/password_change.html', {'form': form})

def history(request):
    return render(request, 'app/history.html')

MOVE_UP_FUNCS = {
    'staff': lambda pk: _move_order_up(StaffModel, pk),
    'customer': lambda pk: _move_order_up(CustomerModel, pk),
}

MOVE_DOWN_FUNCS = {
    'staff': lambda pk: _move_order_down(StaffModel, pk),
    'customer': lambda pk: _move_order_down(CustomerModel, pk),
}
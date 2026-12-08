"""Retain browser observations independently of confirmed price imports."""
import hashlib
import json
from django import forms
from django.db import transaction
from django.shortcuts import render, redirect
from django.views.decorators.http import require_http_methods
from .models import Activity, Supplier
from .views import access, context


class CheckpointForm(forms.Form):
    file = forms.FileField(label='Файл наблюдений (JSON)', required=False, widget=forms.ClearableFileInput(attrs={'accept':'.json'}))
    observations = forms.CharField(label='Наблюдения браузера (JSON)', max_length=800000, required=False,
        widget=forms.Textarea(attrs={'rows':8}))

    def clean_observations(self):
        raw=self.cleaned_data['observations']
        try:
            uploaded = self.files.get('file')
            if uploaded:
                if raw or uploaded.size > 800000 or not uploaded.name.lower().endswith('.json'):
                    raise ValueError()
                raw = uploaded.read().decode('utf-8')
            data=json.loads(raw)
            if not isinstance(data,dict) or data.get('kind') not in ('search','cards'):
                raise ValueError()
            if not isinstance(data.get('job'),str) or not 1<=len(data['job'])<=100:
                raise ValueError()
            if not isinstance(data.get('records'),list) or not 1<=len(data['records'])<=200:
                raise ValueError()
            if not all(isinstance(r,dict) for r in data['records']):raise ValueError()
            supplier=Supplier.objects.get(pk=data['supplier_id'])
        except (ValueError,TypeError,KeyError,UnicodeError,Supplier.DoesNotExist):
            raise forms.ValidationError('Нужны job, supplier_id, kind=search/cards и 1–200 записей records.')
        return {**data,'supplier_id':supplier.pk}


@access('admin')
@require_http_methods(['GET','POST'])
def monitoring_checkpoint(request):
    form=CheckpointForm(request.POST or None, request.FILES or None)
    saved=request.GET.get('saved','')
    if request.method=='POST' and form.is_valid():
        data=form.cleaned_data['observations']
        digest=hashlib.sha256(json.dumps(data,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        with transaction.atomic():
            Supplier.objects.select_for_update().get(pk=data['supplier_id'])
            event=Activity.objects.filter(user=request.user,action='manual_monitoring_checkpoint',details__digest=digest).first()
            if not event:
                from .presence_review import import_presence_research
                from django.core.exceptions import ObjectDoesNotExist
                try:
                    with transaction.atomic():
                        import_presence_research(data)
                except (ValueError, KeyError, TypeError, ObjectDoesNotExist) as error:
                    form.add_error('observations', 'Наблюдения не сохранены: ' + str(error)[:180])
                    return render(request,'procurement/monitoring_checkpoint.html',context(request,form=form),status=400)
                event=Activity.objects.create(user=request.user,action='manual_monitoring_checkpoint',details={**data,'digest':digest})
        return redirect('procurement:monitoring_checkpoint_success',saved=event.pk)
    return render(request,'procurement/monitoring_checkpoint.html',context(request,form=form,saved=saved),status=400 if request.method=='POST' else 200)


@access('admin')
@require_http_methods(['GET'])
def monitoring_checkpoint_success(request,saved):
    event=Activity.objects.filter(pk=saved,user=request.user,action='manual_monitoring_checkpoint').first()
    return render(request,'procurement/monitoring_checkpoint.html',context(request,form=CheckpointForm(),saved=event.pk if event else '',saved_count=len(event.details['records']) if event else 0))

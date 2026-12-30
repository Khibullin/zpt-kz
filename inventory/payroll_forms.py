from datetime import datetime
from django import forms


class SalaryUploadForm(forms.Form):
    month = forms.CharField(label='Месяц расчёта', widget=forms.TextInput(attrs={'type': 'month'}))
    sales_file = forms.FileField(label='Файл продаж Kaspi', widget=forms.FileInput(attrs={'accept': '.xlsx'}))

    def clean_month(self):
        try:
            return datetime.strptime(self.cleaned_data['month'], '%Y-%m').date()
        except (ValueError, TypeError) as exc:
            raise forms.ValidationError('Выберите месяц расчёта.') from exc

    def clean_sales_file(self):
        upload = self.cleaned_data['sales_file']
        if not upload.name.lower().endswith('.xlsx'):
            raise forms.ValidationError('Загрузите исходный файл продаж Kaspi в формате XLSX.')
        if upload.size > 10 * 1024 * 1024:
            raise forms.ValidationError('Файл не должен превышать 10 МБ.')
        return upload

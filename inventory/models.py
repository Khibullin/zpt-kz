from .warehouses import warehouse_code
from django.conf import settings
from django.db import models
import uuid


class PayrollSalesSource(models.Model):
    filename = models.CharField('Файл продаж', max_length=255)
    digest = models.CharField(max_length=64, unique=True)
    original_data = models.BinaryField(editable=False)
    period_start = models.DateField()
    period_end = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)


class PayrollCalculation(models.Model):
    period = models.DateField('Месяц расчёта', help_text='Первое число месяца')
    preliminary = models.BooleanField('Предварительный расчёт', default=True)
    payload = models.JSONField('Данные расчёта')
    created_at = models.DateTimeField('Сохранено', auto_now_add=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, editable=False)
    digest = models.CharField(max_length=64, editable=False)
    sales_source = models.ForeignKey(PayrollSalesSource, null=True, blank=True, on_delete=models.PROTECT, related_name='calculations', editable=False)

    class Meta:
        verbose_name = 'Расчёт зарплаты Рашида'
        verbose_name_plural = 'Расчёты зарплаты Рашида'
        ordering = ['-period', '-created_at', '-pk']
        constraints = [models.UniqueConstraint(fields=['period', 'digest'], name='inventory_unique_payroll_revision')]

    def clean(self):
        super().clean()
        from .payroll import validate_payload
        from django.core.exceptions import ValidationError
        validate_payload(self.payload)
        if self.period and self.period.day != 1:
            raise ValidationError({'period': 'Укажите первое число месяца.'})
        if self.period:
            from datetime import datetime
            try:
                for row in self.payload['rows']:
                    occurred = datetime.strptime(row['date'], '%d.%m.%Y').date()
                    if (occurred.year, occurred.month) != (self.period.year, self.period.month):
                        raise ValueError
            except (ValueError, KeyError, TypeError) as exc:
                raise ValidationError('Все строки должны относиться к выбранному месяцу.') from exc
        if self.pk:
            raise ValidationError('Сохранённая версия неизменна. Добавьте новую версию расчёта.')

    def save(self, *args, **kwargs):
        import hashlib, json
        self.digest = hashlib.sha256(json.dumps({'preliminary': self.preliminary, 'payload': self.payload},
            ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        return f'Рашид · {self.period:%m.%Y} · {self.created_at:%d.%m.%Y %H:%M}' if self.created_at else f'Рашид · {self.period:%m.%Y}'

class ImportBatch(models.Model):
    def __str__(self):
        return f'{self.filename} · {self.as_of}'

    kind = models.CharField(max_length=20)
    digest = models.CharField(max_length=64)
    filename = models.CharField(max_length=255)
    original_data = models.BinaryField(null=True, editable=False)
    as_of = models.DateField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    source_rows = models.PositiveIntegerField(null=True, editable=False)
    period_start = models.DateField(null=True, editable=False)
    period_end = models.DateField(null=True, editable=False)
    observed_at = models.DateTimeField('Время формирования источника', null=True, blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['kind', 'digest'], name='inventory_unique_import')]

class StockSnapshot(models.Model):
    batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT)
    warehouse = models.CharField(max_length=3, choices=[('PP1','PP1 · Азия Грейт'),('PP2','PP2 · Rapida')])
    sku = models.CharField(max_length=120)
    name = models.CharField(max_length=500)
    brand = models.CharField(max_length=150, blank=True)
    quantity = models.PositiveIntegerField(null=True)
    price = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    # SKU proposals are deliberately not merged into physical products without mapping.
    class Meta:
        constraints = [models.UniqueConstraint(fields=['batch','warehouse','sku'], name='inventory_snapshot_sku')]

class KaspiOperation(models.Model):
    batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT)
    fingerprint = models.CharField(max_length=64, unique=True)
    order_id = models.CharField(max_length=120)
    occurred_on = models.DateField()
    operation = models.CharField(max_length=100)
    product = models.CharField(max_length=500)
    revenue = models.DecimalField(max_digits=14, decimal_places=2, null=True)
    commission = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    pay_fee = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    delivery = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    product_bonus = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    review_bonus = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    other_fees = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    source_row = models.JSONField(default=list)
    @property
    def after_fees(self):
        return (self.revenue or 0) + self.commission + self.pay_fee + self.delivery + self.product_bonus + self.review_bonus + self.other_fees

class Item(models.Model):
    def save(self, *args, **kwargs):
        from .labels import brand_name, supplier_name
        self.brand=brand_name(self.brand)
        self.source_supplier=supplier_name(self.source_supplier)
        super().save(*args, **kwargs)

    code = models.CharField('Внутренний код', max_length=120, unique=True)
    name = models.CharField('Название', max_length=300)
    brand = models.CharField('Бренд', max_length=120, blank=True)
    source_supplier = models.CharField('Поставщик исходного остатка', max_length=250, blank=True)
    article = models.CharField('Артикул', max_length=120, blank=True)
    unit = models.CharField('Единица учёта', max_length=15, choices=[('pending','Единица не подтверждена'),('piece','Штука'),('set','Комплект')], default='piece')
    preparation = models.JSONField(default=dict, blank=True, editable=False)
    catalog_product = models.ForeignKey('catalog.Product', null=True, blank=True, on_delete=models.SET_NULL, related_name='inventory_items')
    kaspi_stock_mode = models.CharField(max_length=12, default='review', choices=[('review','На проверке'),('allocated','Распределён между SKU'),('shared','Общий остаток')])
    def __str__(self):
        return f'{self.code} · {self.name}'


class OperationalEvidence(models.Model):
    """Imported order/reserve/shipment evidence never posts warehouse entries."""
    batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT, related_name='operational_rows')
    external_id = models.CharField(max_length=120)
    line_id = models.CharField(max_length=120, blank=True)
    order_id = models.CharField(max_length=120, blank=True)
    sku = models.CharField(max_length=120)
    name = models.CharField(max_length=500, blank=True)
    kind = models.CharField(max_length=20)
    status = models.CharField(max_length=80)
    quantity = models.PositiveIntegerField()
    occurred_at = models.DateTimeField()
    class Meta:
        constraints = [models.UniqueConstraint(fields=['batch','external_id','line_id','sku'], name='inventory_evidence_source_line')]


class KaspiMappingReview(models.Model):
    basis = models.JSONField(default=dict)
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name='kaspi_reviews')
    mode = models.CharField(max_length=12)
    codes = models.JSONField(default=list)
    note = models.CharField(max_length=500)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

class ItemAlias(models.Model):
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name='aliases')
    source = models.CharField('Источник', max_length=15, choices=[('kaspi','SKU Kaspi'),('rapida','Штрихкод Rapida'),('pp1','Артикул PP1')])
    code = models.CharField('Код в источнике', max_length=120)
    multiplier = models.PositiveIntegerField('Единиц учёта в упаковке', default=1)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['source','code'], name='inventory_alias_unique'), models.CheckConstraint(condition=models.Q(multiplier__gte=1), name='inventory_alias_multiplier_positive')]

class StockDocument(models.Model):
    def save(self, *args, **kwargs):
        from django.db import transaction
        with transaction.atomic():
            super().save(*args, **kwargs)
            if not self.bundle_id:
                defaults = dict(kind=self.kind, number=self.external_number, date=self.date, accepted_on=self.date,
                    warehouse=self.warehouse, destination=self.destination, counterparty=self.counterparty,
                    purchase_order_id=self.purchase_order_id, created_by_id=self.created_by_id)
                if self.receipt_key:
                    bundle, _ = GoodsDocument.objects.get_or_create(request_key=self.receipt_key, defaults=defaults)
                else:
                    bundle = GoodsDocument.objects.create(**defaults)
                type(self).objects.filter(pk=self.pk).update(bundle=bundle)
                self.bundle_id = bundle.pk

    def __str__(self):
        return f'№{self.pk} · {self.get_kind_display()} · {self.item.code} · {self.quantity}'

    class Kind(models.TextChoices):
        OPENING='opening','Начальный остаток'
        RECEIPT='receipt','Приход от поставщика'
        TRANSFER='transfer','Перемещение'
        SALE='sale','Отгрузка покупателю'
        RETURN='return','Возврат покупателя'
        ADJUSTMENT='adjustment','Оприходование излишка'
        WRITEOFF='writeoff','Списание / недостача'
        SUPPLIER_RETURN='supplier_return','Возврат поставщику'
    kind = models.CharField('Операция', max_length=15, choices=Kind.choices)
    bundle = models.ForeignKey('GoodsDocument', null=True, blank=True, on_delete=models.PROTECT, related_name='lines')
    purchase_order = models.ForeignKey('procurement.PurchaseOrder', null=True, blank=True, on_delete=models.PROTECT, related_name='stock_receipts')
    related_receipt = models.ForeignKey('self', on_delete=models.PROTECT, null=True, blank=True, related_name='supplier_returns')
    purchase_line = models.PositiveIntegerField(null=True, blank=True)
    receipt_key = models.UUIDField(null=True, blank=True, editable=False)
    item = models.ForeignKey(Item, on_delete=models.PROTECT)
    warehouse = models.CharField('Склад', max_length=32)
    destination = models.CharField('Склад получения', max_length=32, blank=True)
    quantity = models.PositiveIntegerField('Количество')
    unit_cost = models.DecimalField('Себестоимость единицы, ₸', max_digits=14, decimal_places=2, null=True, blank=True)
    counterparty = models.CharField('Поставщик / основание', max_length=250, blank=True)
    external_number = models.CharField('Номер внешнего документа', max_length=120, blank=True)
    date = models.DateField('Дата документа')
    note = models.TextField('Комментарий', blank=True)
    status = models.CharField(max_length=15, choices=[('draft','Черновик'),('posted','Проведён'),('sent','Отправлен'),('partial','Принят частично'),('received','Принят полностью'),('cancelled','Отменён')], default='draft')
    received_quantity = models.PositiveIntegerField(default=0)
    related_sale = models.ForeignKey('self', verbose_name='Исходная отгрузка', on_delete=models.PROTECT, null=True, blank=True, related_name='returns')
    return_condition = models.CharField('Состояние возврата', max_length=15, blank=True, choices=[('good','Проверен, годен к продаже'),('damaged','Брак, исключить из продажи')])
    sale_amount = models.DecimalField('Сумма продажи / возврата, ₸', max_digits=14, decimal_places=2, null=True, blank=True)
    selling_costs = models.DecimalField('Расходы продажи / возвращённые расходы, ₸', max_digits=14, decimal_places=2, null=True, blank=True)
    cost_allocations = models.JSONField(default=list, editable=False)
    total_cost = models.DecimalField(max_digits=16, decimal_places=2, null=True, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        permissions = [("manage_accounting", "Работа в учёте товаров и денег в качестве менеджера")]
        constraints = [models.UniqueConstraint(fields=['item','external_number'],condition=models.Q(kind='sale') & ~models.Q(external_number=''), name='inventory_sale_order_item'),models.CheckConstraint(condition=models.Q(quantity__gte=1), name='inventory_document_positive'),models.CheckConstraint(condition=models.Q(received_quantity__lte=models.F('quantity')), name='inventory_received_limit'),models.CheckConstraint(condition=models.Q(unit_cost__isnull=True)|models.Q(unit_cost__gte=0), name='inventory_cost_nonnegative')]

class StockEntry(models.Model):
    def save(self, *args, **kwargs):
        if self.effective_on is None:
            self.effective_on = self.document.date
        super().save(*args, **kwargs)

    document = models.ForeignKey(StockDocument, on_delete=models.PROTECT, related_name='entries')
    effective_on = models.DateField(null=True, editable=False)
    warehouse = models.CharField(max_length=32)
    quantity = models.IntegerField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

class StockEvent(models.Model):
    document = models.ForeignKey(StockDocument, on_delete=models.PROTECT, related_name='events')
    action = models.CharField(max_length=30)
    quantity = models.PositiveIntegerField()
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

class MoneyAccount(models.Model):
    name = models.CharField('Счёт / касса (тенге)', max_length=150, unique=True)
    opening_balance = models.DecimalField('Начальная сумма, ₸', max_digits=14, decimal_places=2, default=0)
    opening_date = models.DateField('Дата начальной суммы')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    def __str__(self):
        return self.name

class CashEntry(models.Model):
    account = models.ForeignKey(MoneyAccount, on_delete=models.PROTECT)
    date = models.DateField('Дата')
    kind = models.CharField('Операция', max_length=20, choices=[('supplier','Оплата поставщику'),('supplier_refund','Возврат денег от поставщика'),('kaspi','Выплата Kaspi'),('expense','Расход'),('owner_in','Внесение владельца'),('owner_out','Изъятие владельца'),('transfer_in','Перевод: поступление'),('transfer_out','Перевод: списание'),('customer','Оплата покупателя'),('refund','Возврат денег покупателю')])
    amount = models.DecimalField('Сумма, ₸', max_digits=14, decimal_places=2)
    counterparty = models.CharField('Контрагент', max_length=250, blank=True)
    category = models.CharField('Статья', max_length=150, blank=True)
    purchase_order = models.ForeignKey('procurement.PurchaseOrder', on_delete=models.PROTECT, null=True, blank=True, related_name='payments')
    stock_document = models.ForeignKey(StockDocument, on_delete=models.PROTECT, null=True, blank=True)
    goods_document = models.ForeignKey('GoodsDocument', on_delete=models.PROTECT, null=True, blank=True, related_name='payments', verbose_name='Накладная поставщика')
    reference = models.CharField('Номер платежа / основание', max_length=150)
    note = models.TextField('Комментарий', blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(amount__gt=0), name='inventory_cash_positive'), models.UniqueConstraint(fields=['account','reference'], name='inventory_cash_reference')]
    cancelled = models.BooleanField(default=False)
    cancellation_note = models.TextField(blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    cancelled_at = models.DateTimeField(null=True, blank=True)
    transfer_key = models.CharField(max_length=36, blank=True, db_index=True, editable=False)
    @property
    def signed_amount(self):
        if self.cancelled: return 0
        return self.amount if self.kind in ['kaspi','owner_in','transfer_in','customer','supplier_refund'] else -self.amount

class RapidaReference(models.Model):
    batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT)
    article = models.CharField(max_length=120)
    barcode = models.CharField(max_length=120)
    planned = models.PositiveIntegerField()
    accepted = models.PositiveIntegerField()
    class Meta:
        constraints = [models.UniqueConstraint(fields=['batch','article','barcode'], name='inventory_rapida_reference')]


class SupplierItem(models.Model):
    supplier = models.ForeignKey('procurement.Supplier', on_delete=models.PROTECT)
    article = models.CharField(max_length=120)
    brand = models.CharField(max_length=100)
    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name='supplier_links')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['supplier', 'article', 'brand'], name='inventory_supplier_item')]


class PurchaseListing(models.Model):
    order = models.ForeignKey('procurement.PurchaseOrder', on_delete=models.PROTECT, related_name='listing_states')
    line = models.PositiveIntegerField()
    state = models.CharField(max_length=12, choices=[('prepare','Требует подготовки'),('ready','Готово к продаже'),('listed','Выставлено на Kaspi'),('withdrawn','Снято с продажи')], default='prepare')
    url = models.URLField(blank=True)
    price = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    quantity = models.PositiveIntegerField(default=0)
    checked_on = models.DateField(null=True, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['order','line'], name='inventory_purchase_listing_line')]


class GoodsDocument(models.Model):
    """One external document, many immutable stock movements/acceptance events."""
    @property
    def invoice_evidence(self):
        from .supplier_statements import unique_invoice_lines
        return unique_invoice_lines(self.statement_lines.all())

    kind = models.CharField('Операция', max_length=15, choices=StockDocument.Kind.choices)
    number = models.CharField('Номер накладной / документа', max_length=120, blank=True)
    source_kind = models.CharField('Документ-основание', max_length=15, default='waybill', choices=[('waybill', 'Накладная'), ('order', 'Заказ поставщика'), ('other', 'Другой документ')])
    source_number = models.CharField('Номер документа поставщика', max_length=120, blank=True)
    buyer = models.CharField('Покупатель', max_length=250, blank=True)
    date = models.DateField('Дата документа')
    accepted_on = models.DateField('Дата фактической приёмки / отправки', null=True, blank=True)
    warehouse = models.CharField('Склад', max_length=32)
    destination = models.CharField('Склад получения', max_length=32, blank=True)
    counterparty = models.CharField('Поставщик / основание', max_length=250, blank=True)
    purchase_order = models.ForeignKey('procurement.PurchaseOrder', null=True, blank=True, on_delete=models.PROTECT, related_name='goods_documents')
    request_key = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    identity = models.CharField(max_length=64, null=True, unique=True, editable=False)
    note = models.TextField('Комментарий', blank=True)
    evidence_only = models.BooleanField(default=False, editable=False)
    source_lines = models.JSONField(default=list, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.get_kind_display()} · {self.number or "№" + str(self.pk)} · {self.counterparty}'


class SupplierStatement(models.Model):
    """Supplier-confirmed settlements, independent of cash accounts and stock."""
    source_kind = models.CharField(max_length=12, default='statement', choices=[('statement', 'Акт сверки'), ('website', 'Кабинет поставщика')])
    source_url = models.URLField(blank=True)
    supplier = models.ForeignKey('procurement.Supplier', on_delete=models.PROTECT)
    buyer = models.CharField('Покупатель', max_length=250)
    number = models.CharField('Номер акта', max_length=120)
    period_start = models.DateField()
    as_of = models.DateField()
    opening_advance = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    closing_advance = models.DecimalField(max_digits=16, decimal_places=2)
    filename = models.CharField(max_length=255)
    digest = models.CharField(max_length=64, unique=True)
    data = models.BinaryField(editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['supplier', 'buyer', 'number', 'as_of'], name='inventory_supplier_statement_identity')]

    @property
    def calculated_advance(self):
        return self.opening_advance + sum((line.amount if line.kind == 'payment' else -line.amount for line in self.lines.all()), 0)


class SupplierStatementLine(models.Model):
    statement = models.ForeignKey(SupplierStatement, related_name='lines', on_delete=models.PROTECT)
    kind = models.CharField(max_length=10, choices=[('payment', 'Оплата / аванс'), ('invoice', 'Накладная по акту')])
    date = models.DateField()
    reference = models.CharField(max_length=120)
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    purchase_order = models.ForeignKey('procurement.PurchaseOrder', null=True, blank=True, on_delete=models.PROTECT)
    goods_document = models.ForeignKey(GoodsDocument, related_name='statement_lines', null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        ordering = ['date', 'pk']
        constraints = [
            models.UniqueConstraint(fields=['statement', 'kind', 'reference'], name='inventory_statement_line_identity'),
            models.CheckConstraint(condition=models.Q(amount__gt=0), name='inventory_statement_line_positive'),
        ]


class DocumentAttachment(models.Model):
    document = models.ForeignKey(GoodsDocument, on_delete=models.PROTECT, related_name='attachments')
    name = models.CharField(max_length=255)
    digest = models.CharField(max_length=64)
    data = models.BinaryField(editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['document','digest'], name='inventory_attachment_digest')]


class SaleReconciliation(models.Model):
    operation = models.OneToOneField(KaspiOperation, on_delete=models.PROTECT, related_name='reconciliation')
    document = models.ForeignKey(StockDocument, on_delete=models.PROTECT, related_name='kaspi_links')
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)


class ImportPreview(models.Model):
    """Owner-bound review of file bytes before they become imported evidence."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    created_at = models.DateTimeField(auto_now_add=True)
    committed_at = models.DateTimeField(null=True)


class PreviewFile(models.Model):
    preview = models.ForeignKey(ImportPreview, on_delete=models.CASCADE, related_name='files')
    kind = models.CharField(max_length=20)
    filename = models.CharField(max_length=255)
    as_of = models.DateField()
    data = models.BinaryField()
    result = models.CharField(max_length=300, blank=True)
    observed_at = models.DateTimeField(null=True, blank=True)


class ReconciliationBaseline(models.Model):
    """Immutable source checkpoint, independent of warehouse postings."""
    as_of = models.DateField()
    rapida_batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT, related_name='+')
    kaspi_batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT, related_name='+')
    sales_batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT, related_name='+')
    sales_events = models.JSONField(default=dict, editable=False)
    comparison_rows = models.JSONField(default=list, editable=False)
    period_start = models.DateField(null=True, editable=False)
    ledger_cursor = models.PositiveBigIntegerField(default=0, editable=False)
    kaspi_confirmed = models.BooleanField(default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['as_of','rapida_batch','kaspi_batch','sales_batch'], name='inventory_recon_baseline_sources')]


class ReconciliationStockChange(models.Model):
    """One approved Rapida target per item; later sales never reopen that target."""
    rapida_batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT, related_name='+')
    kaspi_batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT, related_name='+')
    sales_batch = models.ForeignKey(ImportBatch, on_delete=models.PROTECT, related_name='+', null=True)
    item = models.ForeignKey(Item, on_delete=models.PROTECT)
    document = models.OneToOneField(StockDocument, on_delete=models.PROTECT, null=True)
    previous_quantity = models.IntegerField()
    target_quantity = models.PositiveIntegerField()
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['rapida_batch', 'item'], name='inventory_recon_stock_once')]


class Warehouse(models.Model):
    """Additional physical warehouses; PP1/PP2 keep their existing codes."""
    name = models.CharField('Название склада', max_length=150, unique=True)
    code = models.CharField(max_length=32, unique=True, default=warehouse_code, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name', 'pk']

    def __str__(self):
        return self.name

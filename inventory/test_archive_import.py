from datetime import date
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from .models import GoodsDocument, StockDocument, StockEntry


def word_file(paragraphs, name='transfer.docx'):
    ns = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
    document = ElementTree.Element('{'+ns+'}document')
    body = ElementTree.SubElement(document, '{'+ns+'}body')
    for text in paragraphs:
        paragraph = ElementTree.SubElement(body, '{'+ns+'}p')
        run = ElementTree.SubElement(paragraph, '{'+ns+'}r')
        ElementTree.SubElement(run, '{'+ns+'}t').text = text
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        archive.writestr('word/document.xml', ElementTree.tostring(document))
    return SimpleUploadedFile(name, stream.getvalue())


class ArchiveWordImportTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser('archive-owner', password='test')
        self.client.force_login(self.user)

    def submit(self, file):
        return self.client.post(reverse('inventory:archive_transfer'), {
            'warehouse':'PP1', 'destination':'PP2', 'date':date.today(),
            'number':'Архив Астана', 'note':'Только история без изменения остатков', 'plan':file,
        })

    def test_original_word_layout_is_archived_once_without_stock_changes(self):
        paragraphs = ['Возврат фильтров из Астаны от Косова Артема', '11.12.2026',
            'AG-PARTS OIL FILTER 4801012010 – 40 штук',
            'Product: Air filter Part No. T151109111 – 66 штук']
        for _ in range(2):
            response = self.submit(word_file(paragraphs))
            self.assertEqual(response.status_code, 302)
        document = GoodsDocument.objects.get()
        self.assertTrue(document.evidence_only)
        self.assertEqual([(r['article'], r['planned']) for r in document.source_lines], [('4801012010', 40), ('T151109111', 66)])
        self.assertEqual(document.attachments.count(), 1)
        self.assertFalse(StockDocument.objects.exists())
        self.assertFalse(StockEntry.objects.exists())
        self.assertContains(self.client.get(response.url), '4801012010')

    def test_word_renamed_as_excel_returns_form_error_instead_of_500(self):
        response = self.submit(word_file(['4801012010 — 40 штук'], name='transfer.xlsx'))
        self.assertContains(response, 'содержимое не соответствует формату')
        self.assertFalse(GoodsDocument.objects.exists())

    def test_broken_file_returns_form_error(self):
        response = self.submit(SimpleUploadedFile('broken.xlsx', b'not a workbook'))
        self.assertContains(response, 'Файл повреждён')
        self.assertFalse(GoodsDocument.objects.exists())

    def test_unsupported_format_returns_clear_error(self):
        response = self.submit(SimpleUploadedFile('old.doc', b'old word'))
        self.assertContains(response, 'Выберите Excel XLSX или Word DOCX')
        self.assertFalse(GoodsDocument.objects.exists())

    def test_unrecognized_word_is_not_silently_saved(self):
        response = self.submit(word_file(['4801012010 — количество неизвестно']))
        self.assertContains(response, 'В документе не найдены товары')
        self.assertFalse(GoodsDocument.objects.exists())

    def test_get_is_read_only_and_has_upload_instructions(self):
        response = self.client.get(reverse('inventory:archive_transfer'))
        self.assertContains(response, 'Накладная перемещения XLSX / DOCX')
        self.assertContains(response, 'не изменяет остатки')
        self.assertFalse(GoodsDocument.objects.exists())


    def test_fractional_or_negative_word_quantity_is_not_partially_imported(self):
        for quantity in ['1,5', '1.5', '-5']:
            response = self.submit(word_file(['4801012010 — 40 штук', 'T151109111 — '+quantity+' штук']))
            self.assertContains(response, 'количество должно быть положительным целым числом')
            self.assertFalse(GoodsDocument.objects.exists())

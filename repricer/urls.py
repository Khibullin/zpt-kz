from django.urls import path

from .views import repricer_dashboard, repricer_product, repricer_save_price, repricer_save_prices, repricer_export
from .manual_collection import manual_start, manual_step, manual_pause, manual_resume
from .kaspi_upload import upload_kaspi_assortment
from .apify_json import repricer_rules, repricer_apify_export
from core.interface_rules import repricer_rules as repricer_guide
from .apify_output import repricer_output_upload, repricer_clear_output, repricer_output_diagnostics
from .apify_api import api_runs, api_attach, api_start, api_step


from .price_upload import prepare_kaspi_prices
from .work_report import work_report
from .comparison import comparison

app_name = "repricer"

from . import pc_collector
from .collector_rules import collector_rules
urlpatterns = [
    path('pc-collector/rules/', collector_rules, name='pc_rules'),
    path('pc-collector/', pc_collector.settings_page, name='pc_settings'),
    path('pc-collector/manifest/', pc_collector.manifest, name='pc_manifest'),
    path('pc-collector/observations/', pc_collector.ingest, name='pc_ingest'),
    path('comparison/<int:row_id>/', comparison, name='comparison'),
    path('work-report/', work_report, name='work_report'),
    path("", repricer_dashboard, name="dashboard"),
    path("rules/", repricer_rules, name="rules"),
    path("guide/", repricer_guide, name="guide_rules"),
    path("apify-json/", repricer_apify_export, name="apify_export"),
    path("apify-output/", repricer_output_upload, name="apify_output"),
    path("apify-clear/", repricer_clear_output, name="apify_clear"),
    path("apify-diagnostics/", repricer_output_diagnostics, name="apify_diagnostics"),
    path('apify/', api_runs, name='apify_api'),
    path('apify/attach/', api_attach, name='apify_attach'),
    path('apify/start/', api_start, name='apify_start'),
    path('apify/<int:pk>/step/', api_step, name='apify_step'),
    path("product/<int:listing_id>/", repricer_product, name="product"),
    path("product/<int:listing_id>/save-price/", repricer_save_price, name="save_price"),
    path("save-prices/", repricer_save_prices, name="save_prices"),
    path("export/", repricer_export, name="export"),
    path("prepare-kaspi-prices/", prepare_kaspi_prices, name="prepare_prices"),
    path("upload-kaspi/", upload_kaspi_assortment, name="upload_kaspi"),
    path("manual/start/", manual_start, name="manual_start"),
    path("manual/<int:run_id>/step/", manual_step, name="manual_step"),
    path("manual/<int:run_id>/pause/", manual_pause, name="manual_pause"),
    path("manual/<int:run_id>/resume/", manual_resume, name="manual_resume"),
]

from core import office_accounts
from django.views.generic import TemplateView
from service_requests.filter_views import request_filters as service_request_filters, personal_request as service_personal_request
from core.office_views import office_home, OfficeLoginView
from core.minimal_public import public_home, public_robots, public_sitemap
from django.contrib.auth.views import LogoutView
from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView, TemplateView

from backend.pwa_views import manifest_json, service_worker_js
from core.go_views import go_redirect, product_whatsapp_redirect
from core.help_views import platform_help_page
from core.seo_views import (robots_txt, sitemap_index, sitemap_products, sitemap_static, sitemap_content, sitemap_organizations, sitemap_kits, sitemap_cities)
from core.directory_seo import city_parts, city_dismantlers, city_sto, city_detailing
from core.editorial_views import editorial_detail, editorial_index
from core.editorial_cron import editorial_daily_trigger
from core.editorial_ai_cron import editorial_ai_trigger
from core.seller_whatsapp_consent_views import (
    seller_portal_whatsapp_consent,
    seller_whatsapp_consent_link,
)
from core.views import (
    parts_sellers_catalog,
    parts_seller_detail,
    view_request_status,
    view_request_status_secure,
    view_buyer_request_history,
    seller_landing,
    register_seller,
    business_gateway,
    short_request_redirect,
)
from core.public_part_request_views import public_part_request
from core.seller_request_link_views import seller_request_link
from core.seller_request_filter_views import seller_request_filters

from service_requests.views import (
    service_request_legacy_result,
    service_request_result,
    services_catalog,
    service_seller_detail,
)
from catalog.views import product_assistant, product_image_search
from catalog.views_zpt_guide import zpt_guide_view


from core.manual_short_link_views import short_link

from core.storefront_migration import preview_redirect, filter_category

urlpatterns = [
    path('filters/<slug:category>/', filter_category, name='store_filter_category'),
    *[path(f'{lang}/', preview_redirect, {'lang': lang}, name=f'preview_{lang}') for lang in ('ru', 'kk', 'zh')],
    *[path(f'{lang}/catalog/<slug:slug>/', preview_redirect, {'lang': lang, 'section': 'category'}, name=f'preview_category_{lang}') for lang in ('ru', 'kk', 'zh')],
    *[path(f'{lang}/product/<slug:slug>/', preview_redirect, {'lang': lang, 'section': 'product'}, name=f'preview_product_{lang}') for lang in ('ru', 'kk', 'zh')],
    *[path(f'{lang}/<str:section>/', preview_redirect, {'lang': lang}, name=f'preview_section_{lang}') for lang in ('ru', 'kk', 'zh')],
    # The root landing performs no product, stock, or finance DB work.
    path('', public_home, name='home'),
    path('robots.txt', public_robots, name='minimal_robots'),
    path('sitemap.xml', public_sitemap, name='minimal_sitemap'),
    path('office/register/', office_accounts.register, name='office_register'),
    path('office/verify/<str:token>/', office_accounts.verify_email, name='office_verify_email'),
    path('office/verify-email/', office_accounts.resend_verification, name='office_resend_verification'),
    path('office/password/reset/', office_accounts.OfficePasswordResetView.as_view(), name='office_password_reset'),
    path('office/password/reset/sent/', TemplateView.as_view(template_name='office/account_form.html', extra_context={'title':'Проверьте почту','notice':'Если аккаунт существует и имеет доступ к кабинету, письмо со ссылкой отправлено.'}), name='office_password_reset_done'),
    path('office/password/reset/<uidb64>/<token>/', office_accounts.OfficePasswordResetConfirmView.as_view(), name='office_password_reset_confirm'),
    path('office/password/reset/complete/', TemplateView.as_view(template_name='office/account_form.html', extra_context={'title':'Пароль изменён','notice':'Войдите с новым паролем.'}), name='office_password_reset_complete'),
    path('office/password/change/', office_accounts.OfficePasswordChangeView.as_view(), name='office_password_change'),
    path('office/password/changed/', TemplateView.as_view(template_name='office/account_form.html', extra_context={'title':'Пароль изменён','notice':'Новый пароль сохранён.'}), name='office_password_change_done'),
    path('office/', office_home, name='office_home'),
    path('office/login/', OfficeLoginView.as_view(), name='office_login'),
    path('office/logout/', LogoutView.as_view(next_page='/office/login/'), name='office_logout'),
    path('office/accounting/', include('inventory.urls')),
    path('office/procurement/', include('procurement.urls')),
    path('s/<str:code>/', short_link, name='manual_short_request'),
    path('t/<str:code>/', short_link, {'telegram': True}, name='manual_short_telegram'),
    path('connect/', include('core.connection_urls')),
    path('service-request/filters/', service_request_filters, name='service_request_filters'),
    path('service-request/personal/filters/<str:token>/', service_request_filters, name='service_personal_filters_button'),
    path('service-request/personal/<str:token>/', service_personal_request, name='service_personal_request'),
    path('service-request/personal/<str:token>/filters/', service_request_filters, name='service_personal_filters'),
    path('sr/<str:token>/filters/', seller_request_filters, name='seller_request_filters_link'),
    path('request-parts/filters/', seller_request_filters, name='seller_request_filters'),
    path('robots.txt', robots_txt, name='robots_txt'),
    path('internal/editorial/daily/', editorial_daily_trigger, name='editorial_daily_trigger'),
    path('internal/editorial/ai/', editorial_ai_trigger, name='editorial_ai_trigger'),
    # Strictly read-only AG Parts server-to-server catalog. Disabled by default.
    path('internal/agparts/v1/', include('catalog.agparts_api_urls')),
    path('sitemap.xml', sitemap_index, name='sitemap_index'),
    path('sitemap-static.xml', sitemap_static, name='sitemap_static'),
    path('sitemap-content.xml', sitemap_content, name='sitemap_content'),
    path('guide/parts/', editorial_index, name='editorial_index'),
    path('guide/parts/<slug:slug>/', editorial_detail, name='editorial_detail'),
    path('sitemap-products.xml', sitemap_products, name='sitemap_products'),
    path('sitemap-products-<int:page>.xml', sitemap_products, name='sitemap_products_page'),
    path('sitemap-organizations.xml', sitemap_organizations, name='sitemap_organizations'),
    path('sitemap-organizations-<int:page>.xml', sitemap_organizations, name='sitemap_organizations_page'),
    path('sitemap-kits.xml', sitemap_kits, name='sitemap_kits'),
    path('sitemap-cities.xml', sitemap_cities, name='sitemap_cities'),
    path('contacts/', TemplateView.as_view(template_name='legal/contacts.html'), name='platform_contacts'),
    path('privacy/', TemplateView.as_view(template_name='legal/privacy.html'), name='privacy'),
    path('zpt-gid/', zpt_guide_view, name='zpt_gid'),

    path('admin/', admin.site.urls),
    path('control/', include('control_panel.urls', namespace='control_panel')),
    path('office/repricer/', include('repricer.urls')),
    path(
        'internal/kaspi/competitor-collector/',
        include('repricer.collector_urls'),
    ),

    path('marketing/', include('marketing.urls')),

    path('payments/', include('payments.urls')),
    path('', include('orders.urls')),

    path('prodavat/', seller_landing, name='seller_landing'),
    path('register/', register_seller, name='register_seller'),
    path('business/', business_gateway, name='business_gateway'),
    path(
        'seller/whatsapp-consent/',
        seller_portal_whatsapp_consent,
        name='seller_portal_whatsapp_consent',
    ),
    path(
        'seller/whatsapp-consent/<path:token>/',
        seller_whatsapp_consent_link,
        name='seller_whatsapp_consent_link',
    ),

    path(
        'r/<int:pk>/<str:token>/',
        short_request_redirect,
        name='short_request_redirect',
    ),
    path(
        'sr/<str:token>/',
        seller_request_link,
        name='seller_request_link',
    ),

    # PWA / browser metadata
    path('manifest.json', manifest_json, name='pwa_manifest'),
    path('service-worker.js', service_worker_js, name='pwa_service_worker'),
    path(
        'favicon.ico',
        RedirectView.as_view(url='/static/images/favicon.ico', permanent=True),
        name='root_favicon',
    ),

    # ZPT MARKET


    # API
    path('api/', include('core.urls')),  # запчасти
    path('api/service/', include('service_requests.urls')),  # СТО / детейлинг

    # FRONTEND REQUEST PARTS
    path(
        'request-parts/',
        TemplateView.as_view(
            template_name='request-parts/index.html'
        ),
        name='request_parts_form',
    ),

    path(
        'request-parts/cabinet/',
        TemplateView.as_view(
            template_name='request-parts/cabinet/index.html'
        ),
        name='request_parts_cabinet',
    ),

    path(
        'request-parts/register/',
        TemplateView.as_view(
            template_name='request-parts/register/index.html'
        ),
        name='request_parts_register',
    ),

    path(
        'request-parts/guide/',
        TemplateView.as_view(
            template_name='request-parts/guide/index.html'
        ),
        name='request_parts_guide',
    ),

    path(
        'request-parts/faq/',
        RedirectView.as_view(url='/zpt-gid/#spravka', permanent=False),
        name='request_parts_faq',
    ),

    path(
        'request-parts/help/',
        platform_help_page,
        name='platform_help',
    ),

    path(
        'zayavka/<int:request_id>/',
        public_part_request,
        name='public_part_request',
    ),

    path(
        'my-request/<int:req_id>/<uuid:access_token>/',
        view_request_status_secure,
        name='view_request_status_public',
    ),

    path(
        'my-request/<int:req_id>/',
        view_request_status,
        name='view_request_status_legacy_public',
    ),

    path(
        'my-requests/<uuid:access_token>/',
        view_buyer_request_history,
        name='view_buyer_request_history_public',
    ),

    # КАТАЛОГ ПРОДАВЦОВ ЗАПЧАСТЕЙ (НОВЫЙ КРАСИВЫЙ URL)
    path(
        'parts-sellers/',
        parts_sellers_catalog,
        name='parts_sellers_catalog_public',
    ),

    path(
        'parts-seller/<int:seller_id>/',
        parts_seller_detail,
        name='parts_seller_detail_public',
    ),
    # Stable city landing routes, publicly available only with real listings.
    path('parts-sellers/<slug:city_slug>/', city_parts, name='seo_parts_city'),
    path('auto-dismantlers/<slug:city_slug>/', city_dismantlers, name='seo_dismantlers_city'),
    path('sto/<slug:city_slug>/', city_sto, name='seo_sto_city'),
    path('detailing/<slug:city_slug>/', city_detailing, name='seo_detailing_city'),

    # СТО / ДЕТЕЙЛИНГ
    path(
        'service-request/',
        TemplateView.as_view(
            template_name='service-request/index.html'
        )
    ),

    path(
        'service-request/cabinet/',
        TemplateView.as_view(
            template_name='service-request/cabinet/index.html'
        )
    ),

    path(
        'service-request/result/<int:request_id>/<uuid:access_token>/',
        service_request_result,
        name='service_request_result_page',
    ),

    path(
        'service-request/result/<int:request_id>/',
        service_request_legacy_result,
        name='service_request_result_unavailable',
    ),

    path(
        'service-request/register/',
        TemplateView.as_view(
            template_name='service-request/register/index.html'
        )
    ),

    path(
        'service-request/guide/',
        TemplateView.as_view(
            template_name='service-request/guide/index.html'
        ),
        name='service_request_guide',
    ),

    path(
        'service-request/faq/',
        TemplateView.as_view(
            template_name='service-request/faq/index.html'
        ),
        name='service_request_faq',
    ),

    path(
        'catalog/services/',
        services_catalog,
        name='services_catalog',
    ),

    path(
        'catalog/services/<int:seller_id>/',
        service_seller_detail,
        name='service_seller_detail',
    ),

    path(
        'catalog/ajax/product-assistant/',
        product_assistant,
        name='catalog_ajax_product_assistant',
    ),
    path(
        'catalog/ajax/product-image-search/',
        product_image_search,
        name='catalog_ajax_product_image_search',
    ),

    path(
        'go/wa/<int:product_id>/',
        product_whatsapp_redirect,
        name='product_whatsapp_redirect',
    ),
    path(
        'go/<slug:destination>/',
        go_redirect,
        name='marketing_go_redirect',
    ),

    path('market/', include('catalog.urls')),
    path('', include('catalog.urls')),

]

# parts sellers routes

from django.urls import re_path

from backend.media_views import serve_media


urlpatterns += [
    re_path(
        r'^products/(?P<path>.*)$',
        serve_media,
        name='media',
    ),
]

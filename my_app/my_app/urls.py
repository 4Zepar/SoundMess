from django.conf import settings
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path, re_path
from django.views.static import serve
from pc_store.forms import ConfirmationLoginForm, RecoveryPasswordForm

from pc_store.views import accounts, artists, authenticator, catalog, errors, library, moderation, playback, pwa, radio, social, wallet

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', catalog.track_list, name='home'),
    path('manifest.webmanifest', pwa.manifest, name='pwa_manifest'),
    path('sw.js', pwa.service_worker, name='pwa_worker'),
    path('catalog/external-search/', catalog.external_search, name='external_search'),
    path('radio/batch/', radio.batch, name='radio_batch'),
    path('radio/metric/', radio.metric, name='radio_metric'),
    path('radio/preferences/', radio.preferences, name='radio_preferences'),
    path('radio/track/<int:track_id>/dislike/', radio.dislike, name='radio_dislike'),
    path('radio/track/<int:track_id>/feedback/', radio.station_feedback, name='radio_station_feedback'),
    path('radio/track/<int:track_id>/listen/', radio.listen, name='radio_listen'),
    path('moderation/catalog/', moderation.catalog_sync, name='moderation_catalog'),
    path('moderation/reports/', moderation.reports, name='moderation_reports'),
    path('moderation/reports/<int:report_id>/resolve/', moderation.resolve_report, name='resolve_report'),
    path('track/<int:track_id>/report/', social.report_content, name='report_track'),
    path('track/<int:track_id>/comment/<int:comment_id>/report/', social.report_content, name='report_comment'),
    path('releases/', catalog.release_list, name='release_list'),
    path('register/', accounts.register_view, name='register'),
    path('account/confirm/<slug:token>/', accounts.confirm_account, name='account_confirm'),
    path('account/resend/', accounts.resend_confirmation, name='account_resend'),
    path('account/recover/', accounts.AccountRecoveryView.as_view(), name='password_reset'),
    path('account/recover/sent/', auth_views.PasswordResetDoneView.as_view(
        template_name='password_recovery.html',
    ), name='password_reset_done'),
    path('account/recover/<uidb64>/<token>/', auth_views.PasswordResetConfirmView.as_view(
        template_name='password_recovery.html', form_class=RecoveryPasswordForm,
    ), name='password_reset_confirm'),
    path('account/recover/complete/', auth_views.PasswordResetCompleteView.as_view(
        template_name='password_recovery.html',
    ), name='password_reset_complete'),
    path('account/change/<str:purpose>/', accounts.change_account, name='account_change'),
    path('profile/menu/', accounts.profile_menu, name='profile_menu'),
    path('profile/settings/', accounts.profile_settings, name='profile_settings'),
    path('profile/language/', accounts.profile_language, name='profile_language'),
    path('profile/appearance/', accounts.appearance, name='appearance'),
    path('profile/audio/', accounts.audio_settings, name='audio_settings'),
    path('profile/audio/save/', accounts.save_equalizer, name='save_equalizer'),
    path('language/', accounts.set_language, name='set_language'),
    path('radio/', radio.radio_page, name='radio_page'),
    path('login/', accounts.LimitedLoginView.as_view(template_name='login.html', authentication_form=ConfirmationLoginForm), name='login'),
    path('login/verify/', authenticator.verify, name='verify_authenticator'),
    path('logout/', accounts.logout_view, name='logout'),
    path('profile/', library.profile_view, name='profile'),
    path('profile/library/view/', library.set_library_view, name='set_library_view'),
    path('library/pin/<str:kind>/<int:item_id>/', library.pin_item, name='pin_item'),
    path('library/pins/order/', library.reorder_pin, name='reorder_pin'),
    path('profile/edit/', accounts.profile_edit, name='profile_edit'),
    path('wallet/top-up/', wallet.wallet_top_up, name='wallet_top_up'),
    path('artists/', catalog.artist_list, name='artist_list'),
    path('artist/<int:artist_id>/', catalog.artist_detail, name='artist_detail'),
    path('artist/<int:artist_id>/queue/', catalog.artist_queue, name='artist_queue'),
    path('artist/<int:artist_id>/tracks/', catalog.artist_tracks, name='artist_tracks'),
    path('artist/<int:artist_id>/similar/', catalog.artist_similar, name='artist_similar'),
    path('artist/<int:artist_id>/releases/', catalog.artist_discography, name='artist_discography'),
    path('artist/<int:artist_id>/follow/', social.toggle_follow, name='toggle_follow'),
    path('feed/', social.feed_view, name='feed'),
    path('artist/application/', artists.artist_application, name='artist_application'),
    path('artist/dashboard/', artists.artist_dashboard, name='artist_dashboard'),
    path('artist/track/<int:track_id>/edit/', artists.track_editor, name='edit_track'),
    path('artist/track/<int:track_id>/visibility/', artists.track_visibility, name='track_visibility'),
    path('upload/', artists.track_editor, name='upload_track'),
    path('support/<int:artist_id>/', wallet.support_artist, name='support_artist'),
    path('favorite/toggle/<int:track_id>/', social.toggle_like, name='toggle_favorite'),
    path('like/toggle/<int:track_id>/', social.toggle_like, name='toggle_like'),
    path('track/<int:track_id>/comments/', social.comments, name='add_comment'),
    path('track/<int:track_id>/comments/page/', catalog.comment_page, name='comment_page'),
    path('track/<int:track_id>/play/', playback.record_play, name='record_play'),
    path('track/<int:track_id>/playback-failure/', playback.playback_failure, name='playback_failure'),
    path('track/<int:track_id>/info/', playback.track_info, name='track_info'),
    path('track/<int:track_id>/audio/', playback.track_audio, name='track_audio'),
    path('album/<int:album_id>/', catalog.album_detail, name='album_detail'),
    path('album/<int:album_id>/queue/', catalog.album_queue, name='album_queue'),
    path('album/<int:album_id>/favorite/', library.add_album_to_favorites, name='add_album_to_favorites'),
    path('album/create/', library.album_editor, name='create_album'),
    path('album/<int:album_id>/edit/', library.album_editor, name='edit_album'),
    path('release/create/', library.album_editor, {'public': True}, name='create_release'),
    path('release/<int:album_id>/edit/', library.album_editor, {'public': True}, name='edit_release'),
    path('album/<int:album_id>/delete/', library.delete_album, name='delete_album'),
    path('album/add-track/', library.add_track_to_album, name='add_track_to_album'),
    path('album/remove-track/', library.remove_track_from_album, name='remove_track_from_album'),
    path('history/add/<int:track_id>/', social.add_to_history, name='add_to_history'),
    path('moderation/', moderation.dashboard, name='moderation_dashboard'),
    path('moderation/actions/<int:action_id>/delete/', moderation.delete_action, name='moderation_delete_action'),
    path('moderation/users/', moderation.users, name='moderation_users'),
    path('moderation/users/<int:user_id>/', moderation.user_detail, name='moderation_user_detail'),
    path(
        'moderation/users/<int:user_id>/balance/',
        moderation.adjust_user_balance,
        name='adjust_user_balance'
    ),
    path('moderation/users/<int:user_id>/update/', moderation.update_user, name='moderation_update_user'),
    path('moderation/applications/', moderation.applications, name='moderation_applications'),
    path(
        'moderation/applications/<int:artist_id>/review/',
        moderation.review_application,
        name='review_artist_application'
    ),
    path('moderation/tracks/', moderation.content_queue, {'kind': 'track'}, name='moderation_tracks'),
    path('moderation/albums/', moderation.content_queue, {'kind': 'album'}, name='moderation_albums'),
    path(
        'moderation/tracks/<int:object_id>/review/',
        moderation.review_material,
        {'kind': 'track'},
        name='review_track'
    ),
    path(
        'moderation/albums/<int:object_id>/review/',
        moderation.review_material,
        {'kind': 'album'},
        name='review_album'
    ),
    path('moderation/comments/', moderation.comments, name='moderation_comments'),
    path('moderation/comments/track/<int:track_id>/', moderation.track_comments, name='moderation_track_comments'),
    path('moderation/comments/<int:comment_id>/delete/', moderation.delete_comment, name='delete_moderated_comment'),
    path(
        'moderation/comments/<int:comment_id>/toggle/',
        moderation.comment_visibility,
        name='toggle_comment_visibility'
    ),
]

if settings.DEBUG:
    urlpatterns += [
        re_path(
            r'^media/(?P<path>(?:avatars|covers|album_covers)/[^/]+)$',
            serve,
            {'document_root': settings.MEDIA_ROOT}
        ),
    ]

handler403 = errors.forbidden
handler404 = errors.not_found
handler500 = errors.server_error

"""Эталон для сравнения с ядром Rust и разработки без сборки. Исключён из поставки."""
from array import array
from collections import Counter
from decimal import Decimal, localcontext
import heapq
import html
import json
from itertools import groupby
import math
import operator
import re
from statistics import median
import unicodedata

from .reference_archive_stream import (
    ArchiveRecords, archive_pack, archive_source, archive_file_header,
)
from .reference_dialog_export_io import (
    dialog_diff_read, dialog_pdf_source, dialog_pdf_wait, dialog_pdf_cleanup, dialog_share_update,
    dialog_archive_source,
)
from .reference_mcp_job_policy import (
    mcp_model_messages, mcp_model_recipient, mcp_model_current, mcp_cancel_allowed, mcp_section_invocation,
    mcp_section_request, mcp_history_target, mcp_result_location,
)
from .reference_mcp_session_state import (
    mcp_start_request, mcp_response_header, mcp_session_handshake, mcp_cache_key, mcp_cache_lookup,
    mcp_catalog_view, mcp_discovery_plan, mcp_review_catalog,
)
from .reference_provider_policy import (
    provider_endpoint, provider_dropped, provider_direct_token, provider_local_models, provider_readiness,
    provider_model, provider_default_check, provider_relink, provider_edit_options, provider_catalog,
    provider_discovered, provider_section_card, provider_summary, provider_submit_report,
)
from .reference_scan_intake import (
    document_stem, scan_selection, scan_tiff_input, scan_admit, scan_track, scan_accept_upload,
    scan_retry_request, scan_restore_lease, scan_finish_lease, scan_layer_status,
)
from .reference_session_rules import (
    session_requires_guard, session_revalidate, session_cache, session_blocks, session_protect_change,
    session_login_form, session_factor, session_factor_response, authenticator_match, authenticator_accept,
    authenticator_attempt, authenticator_ticket, authenticator_recovery_codes,
)
from .reference_translation_intake import (
    translation_lane, translation_track, translation_has_layout, translation_mcp_fields,
    translation_read_plan, translation_read_layer, translation_is_photo, translation_photo_reader,
    translation_layout_mime, translation_source_text, translation_prior_input, translation_reader_access,
    translation_download,
)
from .reference_gallery_operations import (
    GallerySources, photo_guard, photo_series_request, photo_series_input, photo_live_files,
    photo_upscale_job, photo_text_job, photo_release_result, video_remote_view, video_connection,
    video_gateway_list, video_input_frame, video_model_request, video_edit_frame, video_submit_reply,
    video_repeat_request, video_followup, video_start_tasks,
)
from .reference_knowledge_ingest import (
    knowledge_active_source, knowledge_unit_vector, knowledge_ingest_text, knowledge_indexed_text,
    knowledge_search_scope,
)
from .reference_mail_workflow import (
    mail_token_values, mail_token_lookup, mail_public_data, mail_prepare_challenge, mail_validate_code,
    mail_recovery_request, mail_notice_moment, smtp_configured, smtp_transport, smtp_message,
)
from .reference_operator_input import (
    operator_admin_input, operator_email_input, operator_ensure_admin, operator_rotation_ready,
)
from .reference_delivery_settings import (
    push_vapid_key, push_signing_input, push_authorization, push_request, push_subscription_keys,
    push_current_device, push_register, ntfy_server, ntfy_request, notification_failures,
)
from .reference_dialog_tool_actions import (
    dialog_skill_preview, dialog_todo_action, dialog_memory_action, dialog_project_command,
    dialog_project_verify, dialog_command_inputs,
)
from .reference_directory_access import (
    directory_config, directory_view, directory_prepare, directory_transport, directory_bind,
    directory_locations, directory_find, directory_eligible,
)
from .reference_recording_operations import (
    recording_probe, recording_clean_temp, recording_clear_worker, recording_remove_temp,
    recording_worker_reply, recording_playback_block, recording_minutes, recording_source, recording_discard,
    recording_mcp_language, recording_upload_fields, recording_upload_plan, recording_done, recording_edit,
    recording_remove_source, recording_to_chat,
)
from .reference_search_request import (
    search_interval, search_request,
)
from .reference_cleaner_gateway import (
    cleaner_address, cleaner_apply_settings, cleaner_self_check, cleaner_created_context,
    cleaner_client_result, cleaner_prepare_preview, cleaner_add_ticket, cleaner_send_request,
    cleaner_events_url, cleaner_workspace_address, cleaner_manual_credentials, cleaner_manual_settings,
    cleaner_manual_draft,
)
from .reference_cleaner_identity import (
    cleaner_signing_input, cleaner_jwks, cleaner_pending_flow, cleaner_continuation_cookie,
    cleaner_login_action, cleaner_login_request, cleaner_client_auth, cleaner_accepts_body,
    cleaner_token_result, cleaner_user_subject, cleaner_redeem_ticket,
)
from .reference_dialog_preferences import (
    dialog_model_controls, dialog_model_admit, dialog_model_vision, dialog_context_text, dialog_select_model,
    dialog_adjust_profile, dialog_update_role, dialog_update_skill,
)
from .reference_narration_operations import (
    media_start_runner, speech_public_card, speech_publish, speech_check_room, speech_read_language,
    speech_routed, speech_begin_read, speech_begin_saying, speech_allocate_part, speech_begin_join,
    speech_begin_export, speech_export_check, speech_trash_chat, voice_previous_sample, voice_commit_sample,
    voice_probe_model, voice_probe_request,
)
from .reference_shared_files import (
    shared_tree, shared_audience, shared_file, shared_password,
)
from .reference_turn_acceptance import (
    turn_current_dialog, turn_dialog_uploads, turn_current_route, turn_verify_request, turn_accept_user,
    turn_mcp_uploads, turn_pending_input, turn_pending_current,
)
from .reference_workspace_previews import (
    workspace_read_text, workspace_raw, workspace_picture, workspace_image, workspace_upload,
    workspace_pdf_mime, workspace_pdf_source,
)
from .reference_bridge_enrollment import (
    enrollment_request, enrollment_needs_email, enrollment_commit, enrollment_replaced,
)
from .reference_dialog_stream_flow import (
    dialog_usage_refused, dialog_stream_offer, dialog_stream_tools, dialog_part_begin, dialog_part_request,
    dialog_part_decision, dialog_cancelled_stream, dialog_gateway_status,
)
from .reference_worker_operations import (
    worker_probe_tools, worker_tracks, worker_edit_setup, worker_stage_sources, worker_outputs,
    worker_output_records, worker_problem, worker_confirm_start, worker_doctor, worker_process_log,
    workbench_manifest, workbench_retry_check, workbench_upload_check, workbench_results,
    workbench_destination, workbench_deliver,
)
from .reference_admin_actions import (
    access_permitted, access_shared_filter, admin_local_user, admin_finish_probe, admin_prepare_change,
    admin_password_link, admin_directory_binding, admin_listed_addresses, admin_update_addresses,
    admin_valid_tools, admin_storage_probe, admin_record_check,
)
from .reference_board_sections import (
    board_sections, board_history_page, board_history_details,
)
from .reference_dialog_attachment_rules import (
    dialog_layer_output, dialog_scan_route, dialog_create_scan, dialog_translation_file,
    dialog_translation_verify, dialog_project_archive, dialog_preserve_file, dialog_remove_file,
)
from .reference_dialog_summary_flow import (
    dialog_summary_history, dialog_summary_boundary, dialog_summary_api, dialog_summary_mcp,
    dialog_summary_material, dialog_fork_cleaner, dialog_continue_target,
)
from .reference_document_conversion import (
    document_child_request, pdf_open_scan, pdf_count_scan, pdf_read_bitmap, pdf_layout_document,
    pdf_dispatch, office_csv_rows, office_sheet_books, office_read_budget, office_find_converter,
    image_dimensions, image_normalized, image_mask_input,
)
from .reference_media_persistence import (
    media_commit_record, media_begin_write, media_track_writer, media_release_writer, media_write_record,
    media_drop_stream, media_remove_record_files, media_archive_access, media_archive_live,
    media_seek_archive, media_file_response, library_file_path, library_file_asset,
    library_prepare_publication, library_finish_publication, library_change_entries,
)
from .reference_owui_link_state import (
    owui_start_link, owui_switch_link, owui_refuse_link, owui_settled, owui_open_frame, owui_release_event,
    owui_publish_events, owui_await_link, owui_set_chat, owui_detach_link, owui_replace_link,
)
from .reference_owui_requests import (
    owui_listing_issue, owui_certificate_info, owui_verify_certificate, owui_login_result,
    owui_login_conflict, owui_optional_secret, owui_disconnect, owui_revoke_refresh, owui_refreshed,
    owui_tree_view, owui_send_input, owui_message_request, owui_resolved, owui_upload_request,
    owui_processing, owui_upload_too_large,
)
from .reference_document_queues import (
    scan_gateway_request, scan_gateway_reply, scan_retry_plan, document_take_job, document_cancel_request,
    translation_claim, translation_resolve_language, translation_read_scan, translation_read_photo,
    translation_resume_plan,
)
from .reference_file_intake import (
    history_picture_file, history_picture_fit, desktop_package_info, desktop_package, android_package,
    cli_probe_body,
)
from .reference_mcp_transfer_policy import (
    mcp_check_invocation, mcp_allow_files, mcp_checked_bytes, mcp_prepare_file, mcp_chunk_plan,
    mcp_chunk_receipt, mcp_transcript_source, mcp_contract_headers, mcp_status_cached, mcp_status_save,
    mcp_status_list,
)
from .reference_mirror_validation import (
    mirror_scan_result, mirror_check_exclusions, mirror_selected_changes, mirror_new_destination,
    mirror_attach_target, mirror_diff_text, mirror_diff_result,
)
from .reference_owner_security import (
    owner_deactivate, owner_matches_login, owner_clear_browser, owner_session_digest, owner_end_session,
    owner_close_others, owner_emergency, owner_end_access, owner_share_address, owner_revoke_share,
    owner_revoke_everything, owner_revocation_report, owner_search_key, owner_storage, owner_history_result,
)
from .reference_provider_validation import (
    provider_route_record, provider_filter, provider_section_request, provider_gateway_issue,
    provider_routing_issue, provider_supported_sections, provider_link_issue, provider_effort_enabled,
    provider_effort_fields, provider_thinking_mode, provider_probe_urls, provider_unreachable_routes,
    provider_probe_models, provider_probe_refusal, provider_probe_gate, provider_record_probe,
    provider_saved_presets, provider_write_preset,
)
from .reference_dialog_page_files import (
    dialog_page_files, dialog_document_plan, dialog_artifact_source, dialog_artifact_limit,
)
from .reference_gallery_requests import (
    photo_cancel_series, photo_delete_record, photo_slot_plan, photo_read_result, photo_begin_text,
    photo_finish_text, sample_voice_fields, sample_face_plan, sample_face_download, workbench_recording,
    recording_export,
)
from .reference_prompt_commands import (
    prompt_save, prompt_command,
)
from .reference_session_entry import (
    session_admin, session_admit, session_password_start, session_password_finish, session_login_response,
    session_login_failure, session_logout, authenticator_state, authenticator_notice,
    authenticator_issue_challenge, authenticator_verify_challenge, authenticator_passkey,
    authenticator_setup, passkey_verify_registration, passkey_save_registration, session_unlocked,
)
from .reference_snapshot_verification import (
    verify_database, RotationCipher, rotate_database, check_snapshot, snapshot_record, snapshot_result,
)
from .reference_disk_operations import (
    disk_action_request, disk_download_items, disk_next_folder, disk_store_download, disk_stream_plan,
    disk_folder_created, disk_move_folder, disk_stage_chunk, disk_stream_chunk, disk_begin_upload,
    disk_upload_request, disk_check_library,
)
from .reference_dubbing_requests import (
    DubbingText, dubbing_cues, dubbing_line, dubbing_add_sound, dubbing_output, dictation_input,
    dictation_source, dictation_deadline, speech_limit_lookup, speech_limit_result, speech_gateway_reply,
    speech_preset_list, speech_sound,
)
from .reference_file_conversion_flow import (
    FileConversion, file_prepare_fb2, file_searchable_output, file_rpc_access, file_rpc_request,
    file_rpc_failure,
)
from .reference_gateway_transport import (
    gateway_public_ip, gateway_parse_url, gateway_listed_url, gateway_cleaner_guard, gateway_resolve_target,
    gateway_pin_url, gateway_http_plan, gateway_select_client, gateway_socket_plan, gateway_ws_target,
    gateway_pinned_context, gateway_http_client, gateway_cleaner_client,
)
from .reference_service_security import (
    service_oidc_config, service_configuration, service_password_record, service_password_upgrade,
    service_password_matches, service_identifier_seed, service_session_device, service_https_status,
    service_https_message, service_https_failure,
)
from .reference_web_delivery import (
    web_page_response, web_page_document, web_search_fallback, web_video_retry, web_video_result,
    web_video_cleanup,
)
from .reference_workspace_members import (
    workspace_snapshot, workspace_member_event, workspace_member_left, workspace_member_add,
)
from .reference_workspace_turns import (
    workspace_engine, workspace_turn_files, workspace_turn_request, workspace_received,
)
from .reference_directory_delivery import (
    reference_dispatch, reference_mobile, reference_statement, catalogue_search_plan, catalogue_checked_file,
    catalogue_response_route,
)
from .reference_personal_requests import (
    personal_post_reply, personal_lookup_entry, personal_get_ticket, personal_ticket_session,
    personal_stream_response, personal_local_entries, personal_preview_item, personal_preview_options,
    personal_utf8_preview, personal_request_range, personal_chunk_request, personal_reply_field,
    personal_copy_body, personal_link_session, personal_live_link, personal_open_slot,
    personal_snapshot_file, personal_snapshot_chunk, personal_link_token, personal_link_response,
    personal_snapshot_open,
)
from .reference_protected_delivery import (
    protected_api_model, protected_mcp_model, protected_file_queries, protected_require_delivery,
)
from .reference_bridge_updates import (
    bridge_handshake, bridge_socket_frame, bridge_reconnected, bridge_turn_finished, bridge_push_event,
)
from .reference_operator_commands import (
    operator_command, rehearsal_prepare, rehearsal_probe,
)
from .reference_cleaner_delivery import (
    cleaner_studio_token, cleaner_web_access, cleaner_forced_message, cleaner_dialog_route,
    cleaner_check_delivery, cleaner_ready, cleaner_request_target, cleaner_failure_words,
    cleaner_network_error, cleaner_journal_target,
)
from .reference_dialog_access_rules import (
    dialog_share_owner, dialog_agent_owner, dialog_share_detail, dialog_share_notice, dialog_share_days,
    dialog_share_open, dialog_visible_connection, dialog_project_visible, dialog_archive_asset,
    dialog_project_deletable, knowledge_disabled_source,
)
from .reference_dialog_event_rules import (
    dialog_gateway_message, dialog_card_accepted, dialog_short_reasoning, dialog_recovery_event,
    dialog_tool_polls, dialog_image_limit, dialog_reasoning_mode, dialog_consent_exempt,
    dialog_export_selection, dialog_export_error, dialog_selection_document,
)
from .reference_mcp_source_rules import (
    mcp_observe_tools, mcp_offer_status, mcp_shared_clause, mcp_address_key, mcp_media_header,
    mcp_read_restriction, mcp_section_names, mcp_user_scope, mcp_upload_limit, mcp_media_tool,
)
from .reference_media_requests import (
    media_share_row, document_pdf_layers, speech_part_limit, media_archive_request, media_archive_lookup,
    media_archive_plan, media_viewer_access, media_transfer_plan, workbench_tool, workbench_broker_socket,
    workbench_capabilities, workbench_change, workbench_file_response, workbench_release_check,
    workbench_release_reply, workbench_library_access, workbench_check_job, workbench_continuation,
    workbench_finish_input,
)
from .reference_provider_limits import (
    provider_requested_count, provider_destination_current, provider_secret_for_request,
    provider_browser_allowed, provider_address, provider_model_access, provider_model_data,
    provider_failure_message, provider_previous_probes, owui_bad_shape, owui_response_status,
)
from .reference_recycle_actions import (
    recycle_kind, recycle_page, recycle_restore_item, recycle_confirmed_group, recycle_after_confirmation,
    recycle_outcome, cleanup_report, cleanup_due, recycle_complete,
)
from .reference_snapshot_jobs import (
    snapshot_folder, snapshot_daily, snapshot_record_copy,
)
from .reference_workspace_controls import (
    workspace_require_engine, workspace_require_feature, workspace_identifier, workspace_check_turn,
    workspace_mirror_support, workspace_image_tag,
)
from .reference_account_requirements import (
    session_client_ip, session_foreign_origin, session_login_paused, session_login_page, owner_timezone,
    owner_agent_defaults, owner_share_label, session_lock_timeout, session_lock_policy,
    session_hidden_sections, session_media_locked, session_passkey_origin, authenticator_available,
    authenticator_passkey_login, directory_settings_active, directory_identity_lookup,
)
from .reference_spool_io import (
    spool_write, spool_open, spool_read, spool_log, media_discard, media_save_parts, media_file_row,
)
from .reference_bridge_connections import (
    bridge_session_device, bridge_record_event, bridge_connect, bridge_user_links, bridge_email_codes,
    bridge_rotate_key, bridge_enroll_device, bridge_revoke_device, bridge_replacement_losses,
    bridge_install_command, bridge_validate_install, cli_vision_setting, cli_authorize_request,
    cli_prepare_turn,
)
from .reference_project_sharing import (
    dialog_project_owner, dialog_project_scope, dialog_project_create, dialog_project_members,
    dialog_project_recipient, dialog_project_grant, dialog_project_role, dialog_project_revoke,
    dialog_folder_touch, dialog_results_project, dialog_results_count, dialog_project_media,
    dialog_folder_match, dialog_has_children,
)
from .reference_snapshot_files import (
    publish_snapshot, retire_snapshots, publish_rotation, remove_verification, rehearsal_records,
    rehearsal_launch,
)
from .reference_account_actions import (
    account_label, account_dismiss_reset, account_disable, account_delete, account_last_admin,
    account_active_login, account_share_token, account_remove_share, account_link_count, account_exa_key,
    account_queued_deletions, account_directory_guid, admin_cli_result, admin_save_allowlist,
    admin_replace_policy, admin_cli_checks, admin_directory_row, directory_enabled_accounts,
)
from .reference_device_updates import (
    screen_session, notify_disconnect, notify_live_session, notify_unsubscribe, notify_clear_subscriptions,
    notify_expire_endpoint, notify_endpoint, notify_live_chat, account_timezone, screen_seen,
    screen_clear_presence, screen_reset_failures, screen_mobile, screen_delete_pin, screen_set_pin,
    screen_upgrade_pin,
)
from .reference_dialog_messages import (
    dialog_user_message, dialog_message, dialog_expire_browser, dialog_answer_sources, dialog_answer_status,
    dialog_browser_status, dialog_open_cards, dialog_expire_card, dialog_request_text, dialog_cleaner_request,
    dialog_browser_heartbeat, dialog_pending_card, dialog_visible, dialog_document_titles,
    dialog_message_sources, dialog_recent_skill, dialog_update_todo, dialog_has_answer, dialog_latest_choice,
    dialog_new_transcript, dialog_route_attachments, dialog_recover_streams, dialog_before_turn,
)
from .reference_dialog_state import (
    dialog_current, dialog_summary_prefix, dialog_ratio, dialog_busy, dialog_round_limit, dialog_active_ids,
    dialog_create, dialog_last_user, dialog_set_round_limit, dialog_return_to_inbox, dialog_remove_empty,
    dialog_mark_deleted, dialog_owned, dialog_token_budget, dialog_seen, dialog_timezone,
)
from .reference_history_sources import (
    chain_source_image, chain_visible_server, board_active_chats, provider_presets, provider_remove_preset,
    linked_section_rows, linked_model_options, linked_default, linked_models, archive_project_rows,
    archive_dialog_ids, archive_media_location, recycle_daily_usage, recycle_record_purge,
    recycle_dialog_project,
)
from .reference_identity_records import (
    login_failure_count, login_mail_setting, mail_refund, mail_invitation_rows, mail_cancel_invitations,
    mail_set_notice, mail_recipient, mail_consume, mail_consume_bridge, mail_registered, mail_display_link,
    mail_active_invitation, mail_recovery_account, mail_current_address, mail_notice_account,
    authenticator_record, authenticator_redeem, authenticator_remaining, authenticator_login,
    authenticator_challenge,
)
from .reference_service_records import (
    service_put_setting, service_init_setting, operator_account, operator_create, service_setting,
    snapshot_media, operator_account_id, snapshot_schema,
)
from .reference_worker_files import (
    worker_metadata, worker_authorized, worker_stage, worker_save, worker_clean_files, worker_resume_file,
    worker_input_file, library_link, library_publish_batch,
)
from .reference_dialog_uploads import (
    dialog_add_upload, dialog_rescan, dialog_sweep_uploads, dialog_unread_uploads, dialog_flag_upload,
    dialog_drop_upload, dialog_find_upload, dialog_sweep_empty, dialog_preview_guard, dialog_preview_file,
    dialog_export_file,
)
from .reference_workspace_requests import (
    workspace_project, workspace_response_ready, workspace_request_scope, workspace_delivery,
    workspace_stream_user, workspace_grants_expired, workspace_change_role, workspace_completed,
    workspace_clear_attention, workspace_revision, workspace_chat_known, workspace_chat_update,
    workspace_fork_chat, workspace_edit_prompt, workspace_turn_engine,
)
from .reference_access_listing import (
    access_forward, access_admin, access_open, access_group_list, access_memberships, access_system_member,
    access_group_rule, access_server_rules,
)
from .reference_device_settings import (
    notify_preferences, notify_save_preferences, mail_code_setting, session_end, session_device_kind,
    login_identity,
)
from .reference_dialog_streaming import (
    dialog_update_summary, dialog_store_request, dialog_can_search, dialog_protect, dialog_result_image,
    dialog_session_open, dialog_image_count, dialog_scan_state,
)
from .reference_scan_sources import (
    document_source, document_saved_source, document_visible, scan_page_access, document_queue_check,
    scan_pending_ids, scan_counts, scan_slot, scan_lines_source, scan_launch_layer, scan_repeat_job,
    translation_scan_route, translation_scan_ready, translation_enqueue_file,
)
from .reference_cleaner_login import (
    cleaner_authorize, cleaner_grant, cleaner_exchange,
)
from .reference_knowledge_index import (
    knowledge_setting, knowledge_attachment_private, knowledge_shared_catalog, knowledge_attachment_index,
    knowledge_document_start, knowledge_attachment_heads, knowledge_over_quota, knowledge_index_state,
    knowledge_has_queue, knowledge_attachment_doc, knowledge_release_docs, knowledge_owned_base,
    knowledge_live_doc, knowledge_retry_index, knowledge_purge_base, knowledge_purge_doc,
    knowledge_recycle_base, knowledge_recycle_doc, knowledge_active_chat,
)
from .reference_knowledge_material import (
    knowledge_prepare, knowledge_visible_document, knowledge_read_text, knowledge_read_full,
    knowledge_decode_file, knowledge_secret, knowledge_exact_part, knowledge_original, knowledge_masked_fields,
    knowledge_page_marker, knowledge_is_shared,
)
from .reference_personal_delivery import (
    personal_preview_file, personal_inventory, personal_issue_ticket, personal_redeem_ticket,
    personal_stream_live, personal_upload_reply, personal_archive_reply, personal_link_issue,
    personal_link_source, personal_link_target, personal_open_cookie, personal_take_snapshot,
    personal_return_snapshot, folder_issue, folder_links, folder_live, folder_download_check,
)
from .reference_gallery_inputs import (
    photo_upload, photo_upload_mask, photo_merge_mask, photo_fit_mask, photo_upscale_size, photo_decode_reply,
    photo_result_mime, photo_preview_webp, scan_photo_header, scan_photo_png, scan_png_blank, scan_png_glyphs,
    scan_png_contrast, scan_png_heading, scan_png_deskew, gallery_owned, gallery_remote, gallery_variants,
    gallery_text_status,
)
from .reference_mcp_activity import (
    mcp_dialog_media, mcp_media_size, mcp_add_media, mcp_trash_media, mcp_remove_media, mcp_end_history,
    mcp_retry_budget, mcp_trash_gallery, mcp_file_reference, mcp_file_permission, mcp_saved_job,
    mcp_claim_speech_part, mcp_wait_speech_part, mcp_cancel_pending, mcp_active_owner, mcp_history_exists,
    mcp_legacy_transcript, mcp_deleted_result,
)
from .reference_mcp_catalog_state import (
    mcp_model_selection, mcp_catalog_choices, mcp_choose_models, mcp_read_policy, mcp_rotated_stamp, mcp_catalog_offers,
    mcp_observe_catalog, mcp_approve_catalog, mcp_delete_server,
)
from .reference_mirror_operations import (
    mirror_new_group, mirror_set_policy, mirror_save_revisions, mirror_read_pair, mirror_last_sync,
    mirror_decode_versions, mirror_read_snapshot, mirror_write_snapshot, mirror_display_name,
    mirror_project_list, mirror_pair_access, mirror_owned_copy, mirror_is_busy, mirror_transfer_policy,
    mirror_validate_policy, mirror_target_id, mirror_private, mirror_compare_scope, mirror_update_folder,
    mirror_agent_record, mirror_after_work,
)
from .reference_session_checks import (
    session_gate, login_device, passkey_assert, passkey_register,
)
from .reference_mcp_permissions import (
    mcp_confirm_contract, mcp_confirmation_hint, mcp_reached_private, mcp_adopt_search, mcp_media_source_check,
    mcp_pin_source, mcp_repeat_target, mcp_create_ticket, mcp_read_ticket,
)
from .reference_speech_sources import (
    audio_owned, speech_text_input, speech_voice_name, speech_from_mcp, speech_from_model, speech_enqueue,
    speech_chat_rows, speech_read_voice, speech_default, speech_restriction, transcript_card,
    transcript_finish, voice_saved_draft, dub_request, dub_connection,
)
from .reference_owui_accounts import (
    owui_account_card, owui_account_list, owui_duplicate_account, owui_file_live, owui_login_identity,
    owui_store_secret, owui_load_secret, owui_require_login, owui_checked_body, owui_owned_account,
    owui_forget_share, owui_has_draft, owui_forget_draft, owui_add_draft, owui_rename_account, owui_cert_set,
    owui_remove_account, owui_account_version,
)
from .reference_provider_cards import (
    provider_admin, provider_key, provider_passport, provider_snapshot, provider_passport_at,
    provider_set_passport, provider_card,
)
from .reference_disk_requests import (
    disk_member, disk_account_rows, disk_account_row, disk_remove_account, disk_credentials, disk_account_auth,
    disk_validate_payload, disk_account_start, disk_account_finish, disk_path, disk_validate_connection,
    disk_check_status, disk_multistatus, disk_listing, disk_assert_item, disk_export_selection,
    disk_public_link,
)
from .reference_provider_changes import (
    provider_new, provider_patch,
)
from .reference_cleaner_records import (
    cleaner_recover_keys, cleaner_recover_policy, cleaner_private_upload, cleaner_public_endpoint,
    cleaner_speech_blocked, cleaner_stalled_by_owner, cleaner_manual_info, cleaner_begin_manual,
    cleaner_cancel_manual, cleaner_configuration, cleaner_chat_connection, cleaner_forget_route,
    cleaner_manual_active, cleaner_manual_context, cleaner_manual_delete,
)
from .reference_board_sources import (
    board_accounts, board_history_rows, board_speech, board_gallery, board_answers, board_workbench_job,
    board_media,
)
from .reference_dialog_links import (
    dialog_expire_links, dialog_disown_links, dialog_owned_link, dialog_published, dialog_link_card,
    dialog_shared_media, dialog_shared_translation, dialog_public_link, dialog_snapshot_has_file,
    dialog_revoke_chat_link, dialog_revoke_link, dialog_revoke_item_link, dialog_visitor_file,
)
from .reference_directory_search import (
    web_available, web_exa_configured, web_exa_credential, web_exa_result, web_cache_request,
    web_research_source, web_search_choice, web_video_request, web_video_playlist, web_video_track,
    web_video_subtitles, catalogue_connection, catalogue_book_request, catalogue_book_rows, catalogue_profile,
    catalogue_torrent_rows, catalogue_results, catalogue_book_selection, reference_transport,
    reference_rate_series, reference_phone_requests,
)
from .reference_document_formats import (
    document_pdf_pages, document_docx, document_extract, office_package, office_book_data,
    office_workbook_data, office_mail, office_source_text, office_book_metadata, office_word_text,
    office_slide_picture, office_djvu_pdf, office_preview_stage, office_preview_result, pdf_crop_text,
    pdf_spread_images, pdf_merge_source, pdf_thumbnail_data, file_merge_source, file_operation,
    sample_checked_service, sample_checked_image,
)
from .reference_library_templates import (
    library_default_list, library_account_roles, library_account_skills, library_account_role,
    library_account_skill, library_edit_role, library_edit_skill, library_memory_items, library_memory_ids,
    library_memory_enabled, library_memory_forget, library_default_role, library_remove_role_default,
    library_remove_role, library_default_skill, library_remove_skill_default, library_remove_skill,
    library_memory_clear,
)
from .reference_recycle_batch import (
    recycle_reactivate, recycle_reinstate, RecycleBatch,
)
from .reference_admin_reports import (
    admin_record, admin_directory, admin_dashboard, admin_backup_notices, account_event_list,
)
from .reference_bridge_tasks import (
    BridgeInitiator, BridgeMemberTurn, BridgeMirrorTurn, BridgeReceipt, CliIncoming, bridge_turn_reservation,
    bridge_receipt_start, bridge_receipt_abort, bridge_open_call, bridge_result, bridge_check_finished,
    bridge_dispatch, bridge_phone_delivery, cli_busy_reply, cli_prepare_request,
)
from .reference_turn_preparation import (
    turn_context_plan, turn_resume_options, turn_prepare_call,
)
from .reference_database_handles import (
    database_seal_copy,
    database_connect, DatabaseReader, database_history, database_integrity, database_snapshot,
    operator_update_admin,
)
from .reference_dialog_file_io import (
    dialog_file_read, dialog_archive_check, dialog_pdf_result,
)
from .reference_worker_runtime import (
    audio_source_copy, audio_worker_result, spool_workspace, spool_prepare, spool_remove_job, worker_new_state,
    worker_open_job, worker_path_env, worker_quota, worker_step, worker_edit_commands, worker_command_env,
    worker_repeat_command, worker_finish_job, worker_expire_audio, worker_restore_library,
    worker_cancel_staged,
)
from .reference_snapshot_index import (
    snapshot_directory, snapshot_parts,
)
from .reference_device_requests import (
    device_catalog_view, device_activity_sources, device_activity_read, device_activity_finish,
    device_usage_request, device_reset_usage, device_desktop_request, device_desktop_input,
    device_software_request, device_cli_install, device_chat_start, device_new_engine, device_chat_branch,
    device_fork_slot, device_turn_count, device_turn_body, device_chat_options,
)
from .reference_dialog_toolbox import (
    dialog_tool_restricted, dialog_table_sources, dialog_tables_offered, dialog_table_call, dialog_table_audit,
    dialog_tool_specs,
)
from .reference_provider_sections import (
    provider_section_rows, provider_choice, provider_overview_rows, provider_link_card,
)
from .reference_workbench_upload import (
    media_job_policy, media_check_worker, media_owner_job, media_signal_stop, media_retry_folder,
    media_retry_stage, media_upload_chunk, media_finish_upload, media_close_upload, media_start_job,
    media_selection_paths, media_verify_outputs, media_output_path, media_result_asset,
)
from .reference_audio_updates import (
    speech_move_chat, speech_move_to_trash, transcript_rename, transcript_apply_edits, transcript_restore_text,
    transcript_move_to_trash, transcript_interrupted, transcript_discard_edits, transcript_duration,
    transcript_legacy_result, voice_update_name, voice_move_to_trash, voice_medium_location,
)
from .reference_gallery_updates import (
    photo_move_to_trash, media_owned_record, video_move_to_trash, video_drop_unbound, video_has_reservation,
)
from .reference_scan_updates import (
    scan_job_detail, scan_update_name, scan_move_to_trash, scan_remove_record, scan_chat_attachment,
    scan_attach_page, scan_save_coordinates, scan_page_records, scan_recognized_pages, scan_waiting_pages,
    scan_job_record, scan_cancel_state, scan_purge_record, scan_layer_pages, scan_first_page,
    scan_fail_publication,
)
from .reference_translation_updates import (
    translation_job_detail, translation_set_origin, translation_target_language, translation_page_states,
    translation_job_record, translation_waiting_parts, translation_first_box, translation_export_parts,
    translation_scan_progress, translation_source_boxes, translation_export_pairs, translation_repeat_source,
)
from .reference_document_dispatch import (
    scan_apply_revisions,
    document_next_job, document_start_job, scan_has_running, scan_write_attachment, scan_complete_page,
    scan_line_pages, translation_photo_heads,
)
from .reference_owner_lists import (
    account_history_preview, export_media_rows, card_samples, scan_source_sections, search_model_list,
    completed_job_notice, ntfy_devices, provider_list, provider_get, cleaner_renew_workspace,
)
from .reference_project_documents import (
    project_access_read, project_access_list, project_pin_save, project_save_card, project_members_guard,
    project_grant_member, project_tree_read, project_tree_insert, project_chat_results, project_ready_count,
    project_publish_files, project_dialog_files, project_member_documents, project_index_pending,
    project_index_complete, project_index_enabled, project_index_change, project_document_search,
    project_folder_page, project_save_ttl, project_deleted_groups,
)
from .reference_audio_execution import (
    audio_waiting_label, audio_queue_full, audio_store_stage, audio_take_next, audio_resume_queues,
    audio_finish_unstarted, audio_cancel_tasks, speech_batch_rows, speech_chat_page, speech_commit_edit,
    speech_finish_notice, transcript_file_records, transcript_next_text, transcript_after_upload,
    transcript_new_job, transcript_repeat_job, transcript_suggestions, transcript_chat_file, voice_add_record,
    voice_listing, voice_samples_list, voice_sample_access, voice_choose_sample, voice_retire_unused,
)
from .reference_dialog_queries_live import (
    dialog_message_files, dialog_messages_in_order, dialog_turn_snapshot, dialog_pending_scans,
    dialog_visible_list, dialog_apply_patch, dialog_personal_project, dialog_expire_pending,
    dialog_dispatch_reminders, dialog_checkpoint, dialog_estimate_uploads, dialog_estimate_context,
)
from .reference_gallery_dispatch import (
    gallery_start_photo, gallery_start_video, gallery_active_videos, gallery_release_video, gallery_bind_video,
    gallery_video_results, gallery_update_video, gallery_video_detail, gallery_chain_live, media_space_by_type,
    media_has_links, media_forget_cookies,
)
from .reference_knowledge_search import (
    knowledge_worker_next, knowledge_queue_missing, knowledge_visible_ids, knowledge_owner_bases,
    knowledge_available, knowledge_document_views, knowledge_vector_key, knowledge_vector_matches,
    knowledge_rank_candidates, knowledge_record_page, knowledge_mark_deadline,
)
from .reference_project_transfers import (
    project_locate_media, project_resolve_asset, project_new_folder, project_upload_start,
    project_discard_upload, project_receive_block, project_write_block, project_release_block,
    project_accept_block, project_read_block, project_upload_commit, project_section_file,
    project_archive_source, project_zip_selection, project_zip_entries, project_zip_live,
)
from .reference_owner_dashboard import (
    owner_dashboard, login_start, session_handle, account_record_event,
)
from .reference_source_exchange import (
    mcp_get_server, mcp_list_servers, mcp_server_card, mcp_current_headers, mcp_invocation_ready,
    mcp_finish_call, mcp_upload_issue, mcp_upload_target, mcp_reuse_upload, mcp_save_upload,
    mcp_history_record, cleaner_route_owner, cleaner_resolve_route, owui_sent_files, owui_delivery_state,
)
from .reference_content_delivery import (
    reading_voice, reading_origin, delivery_item, delivery_pin_failure, delivery_password_failure,
)
from .reference_project_content import (
    content_groups, content_chat_bases, content_selection, content_available_name, content_preserve,
    content_summary,
)
from .reference_history_listing import (
    history_find, project_history_read, project_history_preview, project_history_save,
    project_history_revoke, project_history_expire,
)
from .reference_mail_invites import (
    invite_prepare, invite_publish, invite_revoke, invite_comment, mail_issue,
)
from .reference_archive_pages import (
    ArchivePages, archive_summary,
)
from .reference_turn_start import (
    turn_edit_target, turn_validate_uploads, turn_cleaner_preview, turn_profile_settings,
    turn_source_tools, turn_budget_check, turn_web_consent, turn_tools_for_estimate,
)
from .reference_provider_checks import (
    provider_profile_document, provider_profile_field, provider_profile_options, gateway_response_object,
    gateway_response_words, provider_key_state, provider_layers, provider_listing, provider_sections,
    provider_check_report, provider_probe_answer, provider_browser_report,
)
from .reference_request_state import (
    creation_epoch, creation_capture, creation_check, CreationBinding, clear_module_caches,
    pinned_client,
)
from .reference_prompt_editions import (
    prompt_version_files, prompt_read, prompt_render, prompt_public, prompt_publish,
)
from .reference_owner_records import (
    owner_profile, owner_access_rows, owner_access_view, restricted_media_rows, protected_dialog,
    protected_mark, protected_source, protected_record, protected_medium, protected_media_batch,
)
from .reference_service_inputs import (
    service_config_fields, service_oidc_fields, smtp_env_fields, smtp_read_settings,
    smtp_prepare_settings, smtp_save_settings, smtp_delivery_status, smtp_record_delivery,
    https_admin_submission,
)
from .reference_tool_responses import (
    guide_resources, file_rpc_input, file_rpc_invocation, file_rpc_download, file_rpc_result,
)
from .reference_wave_audio import (
    wave_clean, wave_audible,
)
from .reference_mcp_file_bridge import (
    mcp_file_permissions, mcp_file_candidates, mcp_file_allowed, mcp_upload_servers, mcp_step_files,
    mcp_chat_servers, mcp_copy_source, mcp_copy_title, mcp_locate_result,
)
from .reference_login_store import (
    login_paused, login_prepare, login_refund, login_current, login_success, login_confirm_prepare,
    login_confirm_finish,
)
from .reference_media_archive import (
    MediaArchive,
)
from .reference_dialog_assets import (
    dialog_usage, dialog_assets, dialog_version_groups, dialog_archive_plan, dialog_page_rows,
    dialog_prior_summary, dialog_attachment_views, dialog_open_uploads, dialog_transcript_consent,
    project_bind_attachments, project_directory_sizes, project_archive_tree, project_expire_files,
    project_purge_trash,
)
from .reference_library_publication import (
    library_start_write, library_after_write, library_folder, library_publication_status,
    library_allocate, library_commit_files, library_clear, media_stage_records,
)
from .reference_project_membership import (
    member_projects, member_project_role, member_agent, member_listing, owner_grants, member_assign,
    member_role_change, member_notify_revoked, member_request_scope,
)
from .reference_provider_store import (
    provider_insert, provider_credentials, provider_update, provider_remove, provider_link,
    provider_unlink, provider_models, provider_default, provider_preset,
)
from .reference_stream_delivery import (
    stream_report, stream_delta, stream_think, stream_step, stream_notes, stream_start_rounds,
    stream_cleaner_update, stream_round_result, stream_mcp_result, stream_scan_status,
    stream_retain_summary,
)
from .reference_worker_launch import (
    worker_download_plan, worker_track_plan, worker_edit_plan, worker_process_line, worker_next,
)
from .reference_operator_store import (
    operator_email, operator_recover, operator_promote,
)
from .reference_backup_store import (
    backup_prepare, backup_check_fields, backup_check_files, backup_rotate_fields,
)
from .reference_mcp_registry import (
    mcp_saved_fields, mcp_add_server, mcp_change_server, mcp_catalog_rule, mcp_load_selection,
    mcp_dialog_set, mcp_catalog_selection, mcp_install_offers, mcp_permitted_source, mcp_call_access,
)
from .reference_media_inspection import (
    approved_program, audio_mp3_file, audio_mp3_files, video_prepare_frame, mime_fallback,
)
from .reference_media_reconcile import (
    backup_inventory,
)
from .reference_mirror_sync import (
    MirrorTransfer, mirror_pair_requests, mirror_record_sync, mirror_begin_manual, mirror_resolution,
    mirror_discovery_query, mirror_address, mirror_display_address, mirror_preview_destinations,
    mirror_destination_valid,
)
from .reference_board_store import (
    board_queues, board_result, board_waiting, board_overview,
)
from .reference_mirror_catalog import (
    mirror_get_copy, mirror_find_copy, mirror_group_members, mirror_unknown_copies,
    mirror_project_counts, mirror_group_clashes, mirror_copy_data, mirror_available_folders,
    mirror_account_map, mirror_catalog_agents, mirror_device_pair, mirror_transfer_config,
    mirror_reassign, mirror_after_turn, mirror_discovery_shared,
)
from .reference_notification_store import (
    notify_backup, notify_device, notify_save, notify_language, notify_languages, notify_set_language,
    notify_subscribe, notify_subscribers, notify_payload, notify_muted, notify_reminders, notify_unread,
)
from .reference_spool_files import (
    WorkerFiles, worker_job_folders, worker_copy_parts, worker_copy_sources,
)
from .reference_dialog_copies import (
    dialog_draft_copies, dialog_fork_base, dialog_fork_history, share_seal_existing,
    share_store_snapshot, share_reserve_attempt, share_release_attempt, share_read_visitor,
)
from .reference_bridge_access import (
    bridge_device, bridge_event_history, bridge_request_read, bridge_chat_engine, bridge_session_user,
    bridge_first_event, bridge_idle_events, bridge_request_log, bridge_metadata_request,
)
from .reference_transfer_settings import (
    disk_commit, disk_select, disk_download_source, disk_transfer_headers, disk_upload_fields,
    media_proxy_setting, media_saved_proxy, media_save_proxy, media_read_cookies, media_save_cookies,
)
from .reference_cleaner_store import (
    cleaner_saved_policy, cleaner_read_settings, cleaner_store_settings, cleaner_manual_activate,
    cleaner_manual_list, cleaner_context_existing, cleaner_commit_personal, cleaner_commit_route,
    cleaner_rejected_key,
)
from .reference_screen_store import (
    screen_snapshot, screen_alive, screen_change, screen_pin_attempt, screen_descriptors,
    screen_passkeys, screen_remove_key, screen_media_sections, screen_stream, screen_unlock,
)
from .reference_agent_commands import (
    agent_project_rows, agent_summary_options, agent_install_state, agent_usage_view,
    agent_search_devices, agent_create_chat, agent_turn_files, agent_extra_settings, agent_start_turn,
    agent_accepted_turn, agent_ack_options, agent_resume, agent_answer_options,
)
from .reference_workbench_jobs import (
    media_verify_job, media_proxy_policy, media_job_view, media_check_queue, media_upload_plan,
    media_stop_job, media_result_file, media_chat_save, audio_stage_files, audio_worker_job,
)
from .reference_owui_store import (
    owui_read_identity, owui_add_account, owui_restore_session, owui_begin_refresh,
    owui_complete_refresh, owui_guard_watch, owui_forget_watchers, owui_send_request,
)
from .reference_archive_store import (
    archive_settings, archive_chat, archive_project, archive_knowledge, archive_related,
    archive_readable,
)
from .reference_file_processing import (
    document_pages, document_parse, office_reading, office_report, file_dispatch, pdf_execute,
)
from .reference_mcp_store import (
    mcp_prepare_run, mcp_record_begin, mcp_download_context, mcp_record_download, mcp_record_state,
    mcp_recover_records, mcp_active_records, mcp_record_page, mcp_retry_record, mcp_close_retry,
    mcp_delete_record, mcp_remove_gallery_file,
)
from .reference_oidc_store import (
    oidc_session, oidc_store_grant, oidc_store_code, oidc_code_owner, oidc_store_access,
    oidc_token_subject, oidc_grant_owner,
)
from .reference_project_delivery import (
    agent_apk_release, project_upload_options, project_verified_image, project_pdf_info,
    preview_relative_images, preview_keep, preview_lookup, project_recipient_ids, project_link_limit,
    project_link_cards, project_link_choice, project_link_charge,
)
from .reference_recycle_store import (
    recycle_listing, recycle_usage, recycle_move_failed, recycle_members,
)
from .reference_admin_store import (
    admin_bind_ldap, admin_user_change, admin_revoke_ldap, account_revoke_links,
)
from .reference_cli_controls import (
    cli_admin_view, cli_save_profile, cli_access, cli_configure_turn, cli_close_turn, cli_active_turn,
    cli_resolve_model, cli_probe_target, cli_check_probe, cli_relay_close, cli_relay_finish,
    cli_relay_receive,
)
from .reference_gallery_history import (
    photo_store, photo_recover, photo_restore_queue, photo_make_series, photo_history_entry,
    video_history_entry, gallery_listing, video_history_counts, video_settle, video_prefix,
    video_repeated, video_poll_groups, gallery_purge, card_videos,
)
from .reference_knowledge_store import (
    chat_memory_save, knowledge_change_source, knowledge_store_index, knowledge_store_document,
    knowledge_check_index, knowledge_next_batch, knowledge_commit_batch, knowledge_catalog,
    knowledge_linked_bases, knowledge_load_scope, knowledge_search_words, knowledge_load_ranked,
    knowledge_citations, knowledge_read_chunk, knowledge_create_base,
)
from .reference_bridge_events import (
    bridge_hello_record, bridge_announce, bridge_remove_link, bridge_forget_session, bridge_live_event,
    bridge_phone_turn, bridge_recover_batch, bridge_reminder_pass, bridge_watch_scope, bridge_can_reopen,
    bridge_refusal_http,
)
from .reference_mail_store import (
    mail_reserve, mail_token_record, mail_bridge_record, mail_code_attempt, mail_invite_accept,
    mail_recover, mail_change, mail_notice_due, authenticator_clear, authenticator_enable,
    authenticator_advance,
)
from .reference_pause_store import (
    pending_save, pending_unanswer, pending_supersede, pending_reopen, pending_reminders,
)
from .reference_translation_history import (
    translation_create, translation_store_source, translation_joined, translation_finish,
    translation_preferences_read, translation_preferences_write, translation_scan_status,
    translation_record_part, translation_record_subtitles, translation_prior_text, translation_requeue,
    translation_recover, translation_restore_queue, translation_import, translation_fetch,
    translation_discard, translation_restore_scans, translation_purge,
)
from .reference_dialog_inputs import (
    dialog_model_window, dialog_model_usage, dialog_turn_question, dialog_known_links, dialog_last_skill,
    dialog_photo_paths, dialog_photo_data, dialog_attachment_card, dialog_artifact_request,
)
from .reference_account_store import (
    account_session_list, account_session_key, account_emergency, account_change_password,
    account_save_profile, account_clear_history,
)
from .reference_scan_history import (
    scan_create, scan_private, scan_retry_input, scan_requeue, scan_repeat_input, scan_history_text,
    scan_attachment_text, scan_complete, scan_edit_page, scan_recover, scan_restore_queue,
    document_stop_waiting, document_interrupt,
)
from .reference_search_store import (
    search_rebuild, search_restore, search_compose,
)
from .reference_project_records import (
    workspace_load, workspace_change, workspace_forget_chat, agent_chat_index, agent_forget_chat,
    project_drop_grants, project_expire_grants, project_revoke_grant, project_leave_grants,
    project_revoked_agents, project_present, agent_mark_read, agent_unread, agent_activity_scope,
    agent_inventory, agent_replace_device,
)
from .reference_turn_history import (
    TurnHistory,
)
from .reference_dialog_store import (
    dialog_invalidate_summary, dialog_start_variant, dialog_choose_variant, dialog_write_user,
    dialog_remove_turn, dialog_save_turn, dialog_receipt, dialog_finalize, dialog_stream_limit,
    dialog_stop_unstarted, dialog_move_chats, dialog_purge_media,
)
from .reference_media_ledger import (
    media_assign, media_queue_files, media_mark_removed, media_batch_paths, media_count_waiting,
    media_sweep, media_detach, media_archive_selection, studio_file_rows, file_link_quota,
    file_link_list, file_link_revocation, file_link_find,
)
from .reference_session_store import (
    session_start, session_load, session_remove, session_forget, session_remember, session_event,
)
from .reference_library_store import (
    library_seed_roles, library_install_roles, library_insert_role, library_insert_skill,
    library_apply_order, library_seed_skills, library_install_skills,
)
from .reference_mirror_tasks import (
    mirror_list_copies, mirror_discovery, mirror_forget_results, mirror_attach, mirror_tree_plan,
    mirror_checkpoint, mirror_check_policy, mirror_copy_status, mirror_inventory_error, mirror_reminder,
)
from .reference_section_store import (
    section_legacy, section_drop_strays, section_adopt, section_settle,
)
from .reference_voice_changes import (
    voice_commit_batch, voice_save_recording, voice_edit_text, voice_remove_member, voice_trash_title,
    voice_can_restore, voice_purge,
)
from .reference_audio_history import (
    audio_settle, audio_cancel_queued, speech_interrupted, speech_notification, speech_sample,
    speech_dialog, speech_purge, transcript_import, transcript_backfill, transcript_playback,
    transcript_detach, transcript_purge,
)
from .reference_access_store import (
    access_save_group, access_delete_group, access_set_members, access_set_rule, access_set_tools,
)
from .reference_mirror_store import (
    mirror_insert_copy, mirror_exclusion_policy, mirror_write_policy, mirror_merge_groups,
    mirror_remove_copy, mirror_held_blobs, mirror_commit_pair, mirror_combine_copies, mirror_place,
    mirror_adopt_row, mirror_adopt,
)
from .reference_project_library import (
    project_tree_query, project_preserve_members, project_results, project_path_id, project_restore_tree,
    project_search_queries, project_index_write,
)
from .reference_worker_recovery import (
    worker_expired, worker_recover, worker_stop_jobs, library_stage, library_measure,
    worker_archive_files,
)
from .reference_sqlite import (
    WriteTransaction, migrate_database, next_account_id, retire_account_id,
)
from .reference_media_stream import (
    MediaBlocks, media_file, media_temporary, media_parts,
    media_cleanup_paths, media_remove_batch, media_purge_query, media_usage_query,
    media_delivery_mime,
)
from .reference_scan_images import (
    scan_png, scan_thumbnail, scan_empty, scan_estimate, scan_straighten, scan_heading_image,
    scan_variant, scan_raster,
)
from .reference_turn_cycles import (
    round_history, round_free_images, round_request, TurnRounds, round_tools, round_count,
    usage_payload, refused_usage, round_refusal, round_text_calls, SummaryBatches,
)
from .reference_bridge_inbox import (
    incoming_frame, dispatch_frame, stop_pending, watch_queue, queue_event, bridge_notification,
    reminder_targets,
)
from .reference_dialog_mutations import (
    chat_photo_header, draft_query, cleaner_documents, dialog_last_query, dialog_history_query,
    dialog_skill_query, dialog_variant_writes, dialog_delete_query, dialog_user_writes,
    dialog_answer_writes, dialog_consent_query, dialog_finish_query, dialog_patch_query,
    dialog_move_query, dialog_streams,
)
from .reference_gallery_flow import (
    photo_input_error, photo_batch, photo_history, photo_variants, photo_need_input,
    photo_cancelled_media, photo_done_cancelled, photo_release_plan, gallery_chain_query,
    gallery_purge_ids, video_submission, video_pick, video_repeat_limit, video_bind, video_progress,
    video_checkpoint, video_watch, video_request_state,
)
from .reference_pdf_operations import (
    pdf_describe, pdf_edit, pdf_upright, pdf_thumbnail, pdf_halves,
    pdf_photo,
)
from .reference_card_snapshot import (
    CardEntries, card_median, card_tick, card_mark,
)
from .reference_document_records import (
    scan_insert, scan_layer_start, scan_layer_finish, scan_store_page, scan_attachment_update,
    scan_queue_query, document_restart, document_begin, document_outcome, translation_insert,
    translation_source, translation_resume, translation_mcp_entry, translation_save_part,
    translation_previous, translation_trash, translation_remove_scan, translation_remove,
)
from .reference_login_records import (
    mail_limit, mail_token_valid, login_notice_query, event_match, event_writes,
)
from .reference_section_edits import (
    connection_key_change, connection_reachable, linked_sections, adopt_links, legacy_links,
    edit_model,
)
from .reference_audio_dispatch import (
    AudioDispatch, audio_source, audio_running, audio_failure, speech_plan, speech_piece,
    speech_current_part, speech_blocked, speech_edit_error, speech_pending, speech_read_route,
    speech_translation_query, transcript_prepare, transcript_display, transcript_retry_selection,
    transcript_legacy_query, transcript_file_query, transcript_text_query,
    transcript_attachment_query,
)
from .reference_mcp_exchange import (
    McpPages, mcp_row_query, mcp_rows_query, mcp_present_ids, mcp_reached_query,
    mcp_enabled_sources, mcp_session_current, mcp_session_result, mcp_check_tools,
    mcp_visible_tools, mcp_valid_catalog, mcp_discovered, mcp_call_arguments, mcp_entry,
    mcp_saved_models, mcp_policy_rows, mcp_call_files,
)
from .reference_web_responses import (
    exa_response, youtube_metadata, web_content, web_redirect, web_limits, web_failure,
    web_cached_page, catalogue_payload, catalogue_download_request, catalogue_download_link,
    catalogue_targets,
)
from .reference_archive_index import (
    ArchiveIndex, export_counts, export_info, export_ticket,
)
from .reference_file_outputs import (
    office_workbook, office_presentation, office_revisions, TemplateWriter, TemplateMerge,
    file_subtitles, file_workflow, file_upload_count, file_action_valid, file_markdown,
    isolated_python_packet,
)
from .reference_mcp_work import (
    mcp_run_size, mcp_run_files, mcp_upload_plan, mcp_speech_batch, mcp_speech_next,
    mcp_history_start, mcp_history_item_query, mcp_history_delete, mcp_gallery_delete,
    mcp_gallery_update, mcp_track_files, McpDownloads, mcp_transfer_candidates, mcp_transfer_query,
    mcp_transfer_files, mcp_transfer_tools, mcp_attachment_consent, mcp_segment_speakers,
    mcp_present_files,
)
from .reference_disk_wire import (
    DiskZip, disk_connection_query, disk_account_write, disk_archive_error, disk_download_error,
    disk_upload_slot, disk_archive_listing, disk_archive_needed,
)
from .reference_cleaner_context import (
    cleaner_context_writes, cleaner_manual_rollback, cleaner_parent, cleaner_route_lock,
    cleaner_route_unlock, cleaner_policy_value, cleaner_should_route, cleaner_redaction,
    cleaner_stalls, CleanerPurge,
)
from .reference_mirror_changes import (
    mirror_pair_write, mirror_pair_view, mirror_snapshot_query, mirror_seal_states,
    merge_copy_writes, mirror_legacy_pair, mirror_peers, mirror_status, mirror_map,
)
from .reference_project_grants import (
    access_query, access_predicate, access_ids, access_rule_ids, grant_query, grant_visible,
    grant_create, grant_update, revoke_grants, revoke_previews,
)
from .reference_translation_delivery import (
    TranslationBuffer, translation_subtitle_hint, translation_instructions, translation_system,
    translation_destination, translation_mcp_answer, scan_tool_page, translation_mcp_error,
    translation_free_recent, translation_upload_name, translation_body_kind, translation_routes,
)
from .reference_owui_delivery import (
    owui_duplicate, owui_attempt_finished, owui_secret, owui_refresh, owui_token_put,
    owui_registration, owui_file_current, owui_watch_query, OwuiFeed, owui_detach, owui_link_for,
    owui_link_closed, owui_publish, owui_listen, owui_unlisten, owui_track, owui_untrack,
    owui_forget_chat, owui_resolve_body, owui_submitted,
)
from .reference_worker_pipeline import (
    WorkerTracker, worker_line_event, worker_ini, worker_version, worker_archive_limits,
    worker_history, worker_partial_target, worker_source_paths, worker_copy_stream,
    worker_reservations,
)
from .reference_job_board import (
    job_selection, job_scans, job_descriptions, job_cards, speech_headers, speech_panels,
)
from .reference_scan_lifecycle import (
    scan_document_plan, scan_excerpt, scan_header, document_model, scan_file_pages, scan_tiff_files,
    scan_render_page, document_queue_limit, scan_terminal, scan_editable, document_pause,
    document_cancel, document_pending_tasks, scan_runners_idle, scan_leased, scan_release_answer,
)
from .reference_media_staging import (
    media_sandbox_rules, media_sandbox_command, media_download_proxy, media_ready, media_owned,
    media_active, media_job_list, media_start_error, media_result_paths, media_result_headers,
    library_prefix, library_edit, library_zip, library_create,
)
from .reference_record_visibility import (
    scope_scans, scan_origins, restricted_assets, search_index_writes, index_document,
    search_metadata_queries, search_metadata,
)
from .reference_share_activity import (
    share_live_filter, share_writes, share_view_writes, share_visitor_query, pending_status,
    pending_cards, pending_queries, pending_prune, pending_targets,
)
from .reference_document_readers import (
    pdf_page_layers, document_member, document_text, office_word, office_slide_text,
    office_mail_text, document_handler,
)
from .reference_maintenance import (
    backup_catalog, backup_selection, backup_listing, backup_complete, backup_status, backup_media,
    service_counters, service_dashboard, admin_effects,
)
from .reference_project_listing import (
    project_member_preview, project_folder_query, project_folder_hidden, project_pending_query,
    project_index_writes, project_text_matches, project_file_matches, project_visible_files,
    project_chat_rows, project_deleted_query, project_trash_visible, project_restore_entry,
    project_ttl_query, chat_project_query, chat_project_pin, chat_project_revoke,
)
from .reference_voice_editor import (
    voice_query, voice_sample_query, voice_activate, voice_insert, voice_draft_payload,
    voice_live_draft, voice_retirement, voice_samples_index, voice_retired, voice_replace,
    voice_add, voice_drop, voice_order, voice_restore_allowed, voice_probe_error,
)
from .reference_audio_wire import (
    audio_operations, audio_packet, audio_job_plan, audio_sandbox, audio_mp3_format, sample_service,
    sample_voice_payload, sample_voice_response, sample_face_request, sample_face_saved,
    sample_image_changed, sample_target, speech_audio_valid, dub_locked, dub_target_matches,
    asr_release, audio_input_error, dictation_error,
)
from .reference_directory_replies import (
    reference_timespan, reference_calendar, reference_day_codes, reference_rates, mts_local,
    gutenberg_file, reference_proxy, reference_route, catalogue_channel, catalogue_redirect,
)
from .reference_notification_plans import (
    job_notice_query, job_notice, unread_scans_query, push_subscription, ntfy_recipients,
    ntfy_write, reminder_intervals,
)
from .reference_knowledge_context import (
    chat_window_result, chat_window_store, chat_fact_write, chat_memory_query, chat_memory_write,
    chat_memory_items, knowledge_private, knowledge_vector_access, knowledge_source_ready,
    knowledge_document_writes, knowledge_quota_query, knowledge_linked, knowledge_chunk_query,
    knowledge_ranked_query, knowledge_intro_query, knowledge_deadline, knowledge_verify_bases,
)
from .reference_spool_tree import (
    worker_tree_usage,
)
from .reference_broker_session import (
    BrokerBody, broker_client, broker_open, broker_finish, broker_forward, broker_outbound,
    broker_socks, ApprovedTool, media_cookie_query,
)
from .reference_document_exports import (
    transcript_docx, scan_docx, text_docx, pairs_docx, scan_pages_text, scan_tables, scan_workbook,
    scan_csv, scan_download,
)
from .reference_login_forms import (
    login_fields, login_html, oidc_form, oidc_ticket_body, oidc_issue_code, oidc_token_write,
    oidc_redeem, session_create, session_change, session_drop,
)
from .reference_turn_controls import (
    TurnCompaction, turn_request_messages, turn_fit_result, turn_retain_queries, turn_web_action,
    turn_mcp_action, turn_builtin_action, turn_tool_response, turn_cleaner_piece, turn_completion,
    turn_scan_query, turn_scan_progress, turn_checkpoint, ChatFeed,
)
from .reference_dialog_exports import (
    dialog_stats_queries, dialog_budget_query, dialog_file_queries, dialog_version_queries,
    dialog_archive_queries, dialog_archive_ready, dialog_archive_missing, ArchiveTransfer,
    dialog_word_setup, dialog_printable, dialog_copy_queries, dialog_copy_ids, project_block_finish,
    project_file_write,
)
from .reference_pdf_batches import (
    pdf_batch, pdf_split_result, pdf_png_result, pdf_document, pdf_table_rows, pdf_result_type,
)
from .reference_project_inputs import (
    photo_form, preview_web_kind, preview_raster, PreviewImages, package_info, package_manifest,
)
from .reference_stream_digests import (
    stream_sha256, stream_zip_sums,
)
from .reference_file_packages import (
    office_checked_collection, office_zip, office_zip_copy, office_zip_edit, office_tab_names,
    office_table_entries, file_template, file_comparison, file_searchable, office_execution,
)
from .reference_gallery_replay import (
    gallery_feed_sql, gallery_row, photo_gateways, photo_route, photo_restart_target,
    photo_restart_job, photo_shutdown, photo_text_view, photo_feed, photo_list_entry, video_feed,
    video_partial, video_unreachable, video_lost, video_repeat_note,
)
from .reference_link_delivery import (
    file_request_headers, file_source_valid, file_link_write, file_link_cards, file_link_slot,
    file_link_matches, file_link_snapshot, file_link_open, folder_link_write, folder_link_query,
    folder_link_audience,
)
from .reference_dialog_library import (
    library_position, library_defaults_query, library_skills_query, library_role_create,
    library_role_update, library_skill_write, library_prior_buttons, chat_skill_choice,
    chat_memory_block, personal_project_query, ProjectWalk, chat_table_query, chat_table_result,
)
from .reference_static_snapshot import (
    static_snapshot, snapshot_text, snapshot_preloads,
)
from .reference_document_batches import (
    scan_spot_lines, scan_spot_groups, scan_saved_boxes, scan_revision_rows, scan_coordinates_query,
    scan_waiting_count, translation_numbered, translation_numbered_result,
    translation_subtitle_updates, translation_scan_notice, translation_set_glossary,
    translation_previews_query, translation_restore_query, translation_expired_scan,
    document_visible_query, document_list_filter,
)
from .reference_dialog_delivery import (
    chat_browser_alive, chat_answer_busy, dialog_message_batch, dialog_snapshot,
    dialog_prior_queries, dialog_variant_choice, dialog_web_controls, dialog_controls,
    chat_photo_url, turn_cancelled, turn_dispatch_result,
)
from .reference_worker_control import (
    worker_budget, worker_failure, worker_waiting, worker_track, media_idle_uploads,
    media_stage_job, media_retry_plan, media_retry_manifest,
)
from .reference_workspace_actions import (
    workspace_read, workspace_writes, workspace_drop, agent_chat_listing, agent_chat_insert,
    agent_chat_state, cli_turn_open, cli_turn_end,
)
from .reference_dialog_rules import (
    dialog_profile_target, dialog_profile_issue, dialog_tool_support, dialog_skill_valid,
    dialog_pending_model, dialog_mcp_usage, dialog_end_round, dialog_tool_batch,
    dialog_shared_record, mcp_upload_start, mcp_upload_verified, mcp_upload_checksum,
    mcp_file_delivery, mcp_search_allowed, mcp_section_gate,
)
from .reference_document_flows import (
    document_layout, scan_gateway_mode, scan_gateway_answer, scan_detail, scan_retry_engine,
    document_mcp_model, translation_photo_parts, translation_repeat_params,
)
from .reference_recycle_queries import (
    recycle_exclusions, recycle_group, recycle_locked, recycle_candidates, recycle_expired,
    recycle_restore, failed_counts, failed_writes, gallery_space,
)
from .reference_account_changes import (
    agent_replacement_query, agent_replacement_writes, agent_key_write, cli_device_owners,
    agent_installer, account_history_counts, account_export_selection, emergency_deletions,
    revoked_notices, history_deletions,
)
from .reference_gateway_settings import (
    gateway_allowed, gateway_same_origin, gateway_options, gateway_addresses, profile_text,
    profile_write, ldap_environment, ldap_reuse, ldap_location_found,
)
from .reference_bridge_requests import (
    receipt_finished, receipt_retry, receipt_rollback, receipt_rollback_done, agent_request_args,
    agent_request_start, agent_request_result, recovered_event, agent_session_valid,
)
from .reference_activity_queries import (
    active_accounts, history_queries, visible_jobs, job_results, trash_query, storage_queries,
    takeout_media_query, takeout_filenames,
)
from .reference_agent_dispatch import (
    bridge_arguments, bridge_window, bridge_options, bridge_visible, bridge_engine, engine_error,
    usage_options, software_options,
)
from .reference_agent_feed import (
    agent_devices, refresh_targets, device_events, activity_devices, activity_grants,
    activity_sessions, activity_visible, expire_agent_previews, forget_agent_preview, AgentFeed,
)
from .reference_agent_files import (
    project_edit, project_file_operation, project_upload_name, project_upload_part, project_pdf_text,
    project_preview_text, visualization_source, visualization_directory, project_image_payload,
    project_image_mime, desktop_operation, desktop_open,
)
from .reference_agent_json import (
    json_encode, json_decode, json_bytes, json_utf8_size, table_json, bridge_json_bytes, bridge_socket_text,
    mirror_json, mirror_digest,
)
from .reference_agent_turns import (
    agent_actions, agent_search_page, chat_quota, studio_session, recovered_ids, agent_turn_request,
    reserve_turn, restore_turn, sync_intent,
)
from .reference_audio_transport import (
    asr_request, asr_result, asr_text_segments, tts_request, audio_environment, audio_sources,
    audio_compatible, dub_translation, dub_upload, dub_parameters,
)
from .reference_backup_checks import (
    management_pairs, backup_retired, backup_integrity, backup_schema, backup_relations,
    backup_secrets, backup_space, backup_file,
)
from .reference_bridge_lifecycle import (
    agent_welcome, bridge_frame_json, bridge_frame_kind, bridge_event_done, bridge_event_targets,
    bridge_watchers, bridge_unsubscribe, bridge_close_targets, bridge_push_body, bridge_reminders,
    bridge_prune_cards, bridge_unread,
)
from .reference_broker_wire import (
    worker_credential, service_packet, proxy_packet, proxy_connect, socks_packets, socks_reply,
    broker_ips,
)
from .reference_catalogue_routes import (
    catalogue_origin, catalogue_account, catalogue_file_route, catalogue_headers, catalogue_recall,
    catalogue_response, catalogue_selection, catalogue_unpacked,
)
from .reference_chat_library import (
    chat_project_fields, chat_project_card, chat_project_list, chat_member_preview, shared_dialog,
    library_text, library_role_defaults, library_skill_defaults, project_file_bindings,
    project_trash_bindings, project_upload_mode, project_block_action, project_chat_selection,
    project_zip_tree,
)
from .reference_cli_session import (
    cli_settings, cli_valid_endpoint, cli_bind_profile, cli_target_model, cli_probe_result,
    cli_check_plan, cli_check_reply, cli_response_status, CliChunks,
)
from .reference_connection_rules import (
    connection_secret, endpoint_problem, provider_problem, gateway_problem, via_problem,
    connection_flags, connection_effects, section_changes, section_overview, cleaner_policy,
    cleaner_config, cleaner_public, ntfy_origin,
)
from .reference_creation_epoch import (
    CreationEpoch,
)
from .reference_delivery_rules import (
    delivery_languages, ntfy_targets, ntfy_previous, ntfy_issue, push_headers, notice_visible,
    smtp_environment, smtp_control, smtp_destination, smtp_apply, mail_invite_links,
    mail_invite_body, mail_public_fields, session_cards, profile_exa_key,
)
from .reference_device_catalog import (
    enrollment_fields, device_details, refresh_catalog, device_event_filter,
)
from .reference_diagnostics import (
    probe_millis, probe_down, probe_urls, probe_route, probe_layers, probe_model_ids,
    probe_discovery, probe_refused, probe_result, browser_check, profile_refusal,
)
from .reference_tool_execution import (
    turn_call_guard, turn_confirm_view, turn_fit_builtin, turn_record_call, turn_image_name,
    turn_resume_state, turn_resume_tools, turn_parts_extend, turn_part_start, turn_part_result, turn_part_finish,
    turn_part_error, turn_memory_text, turn_memory_refusal,
)
from .reference_cleaner_tickets import (
    cleaner_ticket_space, cleaner_ticket_forget, cleaner_ticket_expire, cleaner_ticket_take,
    cleaner_retry_queries, cleaner_cleanup_status, cleaner_cleanup_request, cleaner_identifier,
    cleaner_journal, cleaner_changed_settings, cleaner_manual_owner,
)
from .reference_project_commands import (
    skill_reorder, skill_bindings, role_bindings, builtin_button_sets, project_tool_children,
    project_command_file, project_command_text, project_document_id, isolated_python_command, isolated_python_env,
    file_preparations, file_conversion_target, file_table_preview,
)
from .reference_mcp_catalogue import (
    McpReply, mcp_decode, mcp_headers, mcp_source_card, mcp_empty_card, mcp_full_card,
    mcp_record_offers, mcp_tool_names, mcp_chat_source_card, mcp_section_catalog,
    mcp_history_query, mcp_retry_update, mcp_retry_finish,
)
from .reference_owui_socket import (
    owui_socket_action, owui_link_failure, owui_resume_tasks, owui_transfer_link, owui_drop_waiting,
    owui_cached_token, owui_draft_cleanup, owui_sent, owui_signal, owui_watcher_close,
)
from .reference_dialog_queries import (
    dialog_list_query, dialog_page_query, dialog_attachments_query, dialog_scans_query, dialog_dependencies_query,
    project_member_queries, media_ordering, studio_files_query, project_dialog_files_query,
    project_member_files_query, project_trash_queries, fork_dialog_values, fork_bindings, fork_drafts,
)
from .reference_download_tickets import (
    personal_ticket, section_ticket, personal_cookie, personal_download, personal_upload_headers,
    mcp_stream_headers, personal_link_range, snapshot_evictions, personal_preview_lookup, personal_preview_store,
)
from .reference_turn_text import (
    TurnText, turn_thought, turn_thought_end, turn_card_wait, turn_output_full, turn_scan_failure,
)
from .reference_mcp_attachments import (
    McpFileNotes, mcp_file_targets, mcp_file_consent, mcp_file_line, mcp_result_servers, mcp_result_entry,
    mcp_skipped_steps,
)
from .reference_dialog_turns import (
    turn_parameters, browser_turn, browser_answer, browser_answer_fields, dialog_title,
    dialog_model_changed, dialog_patch_fields, dialog_profile_fields, dialog_page_view,
    dialog_source_flags, turn_history_policy, pending_answer, pending_signature,
    pending_resume_fields, chat_prompt_date, chat_tool_rounds, chat_history_excerpt,
    chat_summary_head,
)
from .reference_disk_transfers import (
    disk_login, disk_accounts, disk_duplicate, disk_settings, disk_destination, DiskDownload,
    disk_issue, DiskZipBuffer, disk_upload_event,
)
from .reference_scan_review import (
    scan_ink, scan_levels, scan_rgb, scan_wait, ScanReview, scan_external, scan_repeat_files,
)
from .reference_translation_pieces import (
    TranslationPieces, translation_detected, translation_direction, translation_prompt, translation_export,
    translation_detail, translation_layout, translation_blocks, translation_text_input,
    translation_preview_ids, translation_glossary_rows, translation_preferences,
)
from .reference_knowledge_queries import (
    knowledge_bases_query, knowledge_scope_query, knowledge_search_queries, knowledge_quota, knowledge_groups,
    knowledge_chat_bases, knowledge_filter, knowledge_reveal, knowledge_full, knowledge_reference,
    knowledge_hit_ids, deadline_query, deadline_lookup, lookup_finish,
)
from .reference_pdf_layers import (
    pdf_overlay, pdf_bitmap, pdf_layout_pages, pdf_rotation, pdf_combine, pdf_archive, pdf_table_parts,
)
from .reference_office_packages import (
    WorkbookRows, office_sheet, office_archive, office_copy, office_pack, office_unpack, office_epub,
    office_slides, office_slide_image, OfficeCommands,
)
from .reference_document_queries import (
    scan_pending_query, scan_progress_query, scan_occupancy_query, scan_retry_query, scan_retry_updates,
    translation_queue_query, translation_columns, translation_parts_query, knowledge_index_queries,
    knowledge_document_query,
)
from .reference_directory_requests import (
    reference_http, reference_refusal, reference_period, calendar_requests, rates_requests, reference_library,
    reference_books, reference_action, MtsBatch,
)
from .reference_document_worker import (
    document_job_input, document_job_output, document_job_value, document_reader, document_pdf_text,
    document_zip_entry, office_djvu, office_reader, table_objects, table_output,
)
from .reference_document_jobs import (
    scan_model, scan_payload, document_card, document_stop_tasks, scan_users, scan_leases, scan_files,
    scan_page_change, scan_to_chat, scan_attachment_view, translation_scan_stage, translation_work,
    translation_choices, translation_scan_failure, KnowledgeTurn,
)
from .reference_document_steps import (
    office_request, office_header, office_size, office_result, office_environment,
    document_environment, pdf_inputs, pdf_merge, pdf_png_names, pdf_crops, sheet_chart,
    sheet_conditions, slide_content,
)
from .reference_file_zip import (
    StoredZip,
)
from .reference_gallery_state import (
    gallery_filters, gallery_mcp_query, photo_bind_series, photo_end_queued, photo_cancel,
    photo_tasks, photo_accept_text, photo_deliver, photo_release_ocr, photo_release_wait,
    video_sources, video_ancestors, video_mcp_chain, video_repeat_source, video_repeat_items,
)
from .reference_history_queries import (
    lock_expired, lock_selection, hidden_records, search_queries, search_detail_query, job_queries,
    history_cursor,
)
from .reference_knowledge_tasks import (
    knowledge_rows, knowledge_complete, knowledge_attached, knowledge_head, knowledge_embeds,
    knowledge_vectors, knowledge_rerank, lookup_name, lookup_period, lookup_uploads, deadline_keys,
    knowledge_title, knowledge_source,
)
from .reference_layout_editor import (
    fill_nodes, filled_document, LayoutEditor, translation_layer, translation_sources,
    translation_batch,
)
from .reference_lookup_requests import (
    web_destination, research_page, youtube_command, reference_limit, gutenberg_download,
    mts_directory, mts_headers, mts_requests, mts_credential, rates_params, video_overview,
)
from .reference_mcp_pipeline import (
    mcp_clean_text, mcp_user_files, mcp_section_models, mcp_model_settings, mcp_selected_models,
    mcp_tool_error, mcp_job_id, mcp_job_status, mcp_job_result, mcp_inline_audio, mcp_upload_payload,
    mcp_clone_supported, mcp_history_files, mcp_history_page, mcp_retry_ids,
)
from .reference_mcp_session import (
    mcp_ids_valid, mcp_name_valid, mcp_connection_values, mcp_session_valid, mcp_signature,
    mcp_review, mcp_contract_decision, mcp_catalog_tools, mcp_chat_tools, mcp_without_specs,
    mcp_section_tools, mcp_cache_put, mcp_cache_forget, mcp_chat_media,
)
from .reference_media_records import (
    media_storage_path, media_purge_values, media_waiting_filter, media_orphan_batch,
    media_archive_expire, media_archive_create, media_archive_get, media_archive_entries,
    library_unpublished, library_item, library_destination, library_committed, library_transfers,
)
from .reference_gallery_records import (
    gallery_ancestors, photo_recovery, photo_record, photo_prune, photo_acknowledge, photo_forget, video_record,
    video_completion,
)
from .reference_bounded_body import (
    mime_entry, picture_history, picture_encoded, media_references, media_selected, BoundedBody,
)
from .reference_audio_queue import (
    audio_queue_ahead, audio_queue_drop, audio_resume, audio_active_jobs, audio_stop_plan, audio_unstarted,
    audio_wait, audio_initial, audio_finish, speech_insert, transcript_insert, transcript_retry,
    transcript_completed, transcript_media,
)
from .reference_worker_schedule import (
    worker_download_records, worker_retry, worker_progress, worker_publication, worker_cleanup_paths,
    worker_candidate, worker_launcher, worker_edit, worker_usage, WorkerPipe, WorkerSchedule,
)
from .reference_broker_policy import (
    media_cache_policy, broker_settings, broker_service_policy, broker_proxy_config, broker_admission,
    broker_worker_packet, broker_proxy_steps, broker_http_ok, broker_tunnel_tasks,
)
from .reference_disk_resources import (
    disk_account, disk_upload_path, disk_collections, disk_root_error, disk_folder, disk_matches, disk_public,
    disk_resource_properties, disk_archive_names, disk_download_token, disk_download_headers, disk_put_headers,
    TransferBudget,
)
from .reference_voice_samples import (
    voice_revision, voice_asr_error, voice_title, voice_batch_title, voice_draft_info, voice_draft_ids,
    voice_archive, voice_batch_queries, voice_sample_title, voice_restore_counts, voice_media,
)
from .reference_media_workbench import (
    library_source_list, library_change_name, library_response, media_transcribe_type, media_confirm,
    media_resume_error, media_required_input, media_upload_limit, media_result_name_at, media_release_cache,
    media_chat_record,
)
from .reference_web_requests import (
    web_arguments, web_call_plan, web_call_arguments, web_call_label, web_exa_headers, web_page_target,
    web_page_headers, catalogue_setting, catalogue_search, catalogue_items, catalogue_store, approved_files,
)
from .reference_speech_history import (
    speech_latest, speech_chat_query, speech_source_refusal, speech_origin, speech_translation_routed,
    speech_patch, speech_download_headers, speech_part, speech_cached_limits, speech_store_limits,
    transcript_headers, transcript_file_info, transcript_patch, transcript_response, transcript_payload,
)
from .reference_media_runner import (
    worker_tools, worker_download_commands, worker_reuse, worker_needs, worker_job_services,
    worker_secrets, worker_command, worker_begin, worker_event, media_resume_info, media_job_log,
    media_source_status, media_proxy_mode, media_job_inputs, media_job_page, media_job_space,
)
from .reference_mirror_transfer import (
    mirror_rules, mirror_relink, mirror_listing, mirror_probe, mirror_states, mirror_auto_action,
    mirror_started, mirror_running, mirror_targets, mirror_same_address, mirror_destination,
)
from .reference_multipart import (
    multipart_form, history_fit, photo_fields,
)
from .reference_oidc_fields import (
    oidc_metadata, oidc_request, oidc_grant, oidc_bearer, oidc_ticket, oidc_profile,
)
from .reference_owui_session import (
    owui_label, owui_base, owui_host, owui_id_valid, owui_fingerprint, owui_cert_error, owui_server,
    owui_signin, owui_identity, owui_session_valid, owui_attempt, owui_merge_chats, owui_model_list,
    owui_file_card, owui_link_update, owui_wire_token, owui_wire_refusal, owui_pending_ids,
    owui_rekey, owui_waiting,
)
from .reference_picture_pipeline import (
    picture_normalize, picture_mask, picture_brush, picture_merge, picture_thumbnail,
    picture_upscale, picture_result, video_frame, video_motion,
)
from .reference_recording_report import (
    RecordingBatch, minutes_document,
)
from .reference_reply_export import (
    reply_word_body, reply_remaining_formats, chat_print_tag, chat_print_html, chat_pdf_env,
    chat_archive_size, chat_archive_crc, chat_archive_create, chat_archive_lookup,
)
from .reference_scan_pipeline import (
    document_stage, photo_reader, scan_tiff, scan_uploads, scan_edited, scan_box_rows, scan_page_ref,
    scan_progress, scan_attempt, scan_mcp_result,
)
from .reference_record_pages import (
    archive_page, archive_gallery_page, archive_parts, archive_protected, archive_sources, search_snippets,
    search_models, activity_replies, activity_gallery, activity_typical, activity_minutes,
    section_update,
)
from .reference_record_access import (
    media_scope_query, restricted_query, stream_session, section_protected, section_rows,
    connection_rows, event_page, event_prune,
)
from .reference_connection_state import (
    connection_record, connection_recipient, connection_snapshot, connection_patch_values,
    connection_moved, connection_display, section_resolve, section_ready, thinking_models,
    group_name, token_hint,
)
from .reference_directory_identity import (
    ldap_connection, ldap_filter, ldap_login, ldap_guid_filter, ldap_batches, ldap_identities,
    ldap_removed, oidc_basic, oidc_continuation, oidc_pending, oidc_return,
)
from .reference_agent_exchange import (
    cli_delivery, cli_response, agent_session_tag, agent_device_name, agent_request_frame,
    agent_reply_data, agent_pending, phone_scope, agent_text_valid, agent_rights, agent_turn_plan,
    agent_shared_args, agent_notice, agent_notice_owner,
)
from .reference_project_state import (
    workspace_tabs, workspace_pin_data, workspace_stale, mirror_candidates, mirror_source_info,
    mirror_policy, mirror_member, mirror_compare, mirror_pair_ok, mirror_settings,
)
from .reference_account_delivery import (
    session_label, share_titles, account_share, service_summary, backup_alert, push_payload,
    quiet_hours, login_family,
)
from .reference_project_assets import (
    folder_depth, project_selected_rows, project_file_fields, project_visible_items,
    project_archive_chat,
)
from .reference_section_tools import (
    section_offer, mcp_rule_block, diarize_models, dub_sources,
)
from .reference_tool_policy import (
    mcp_save_policy, mcp_keep_fields, mcp_updated_fields, mcp_same_server, mcp_upload_refusal,
    mcp_copy_allowed, mcp_source_current, mcp_contract_failure, contract_path, model_step_text,
    profile_tool_count, pending_tool_key, forced_cleaner_issue,
)
from .reference_server_fields import (
    studio_revision, studio_instance, service_origins, oidc_endpoint, oidc_settings, service_proxy,
    lookup_route, authenticator_input, authenticator_uri, backup_labels, preview_size, preview_hold,
    preview_owner, preview_check,
)
from .reference_session_state import (
    session_view, login_buckets, password_length, login_delay, challenge_issue, challenge_take,
    challenges_forget, screen_state, admin_changed_fields, response_headers,
)
from .reference_source_policy import (
    protected_source_sql, protected_record_sql, protected_media_sql,
)
from .reference_speech_records import (
    speech_batch, speech_notice, speech_previous, speech_chat_cursor, speech_release_models,
    speech_clip_limit, speech_group, transcript_detail, transcript_stored, transcript_legacy_values,
    transcript_ready, transcript_stem, transcript_attachment, transcript_attachment_view,
    voice_gateway, voice_changes,
)
from .reference_stream_round import (
    ChatRound, mcp_thought, mcp_delta, stream_call_key, held_tools, compacted_dialog,
    summary_layout_fits, summary_request, stream_sse,
)
from .reference_relay import (
    cli_part, cli_route, cli_request,
)
from .reference_tab_state import (
    workspace_doc, workspace_pins, tab_open, tab_close, tab_move, expire_receipts,
)
from .reference_channel import (
    bridge_runtime, turn_answers, attachment_error, completion_notice, reminder_due, watching_chat, chat_windows,
)
from .reference_binary import (
    base64_text, base64_data,
)
from .reference_folder import (
    path_suggestions, path_search, bridge_strings, git_comparison, FolderArchive,
)
from .reference_mirror_view import (
    copy_repositories, copy_choices, copy_matches, mirror_exclusions, mirror_peer, mirror_overview,
)
from .reference_endpoints import (
    endpoint_entry, endpoint_key, endpoint_named, host_header, upstream_words, cleaner_headers, api_root,
)
from .reference_probes import (
    passport_view, passport_probe, probe_request, retry_probe, probe_snapshot,
)
from .reference_models import passport_entries
from .reference_section_links import (
    section_links, model_local, transcript_choices, accepted_sections, section_denial, section_kept, section_first, section_link_view, granted_capabilities,
)
from .reference_screen import (
    lock_sections, lock_route, shared_media_scope, locked_item_kinds,
)
from .reference_user_settings import (
    agent_choices, profile_patch, access_groups, access_tools,
)
from .reference_http_views import (
    static_version, import_hash, static_entry, static_reply, static_cache, render_page, page_field, login_target, device_class, forwarded_ip, request_origin, invalid_request,
)
from .reference_export_state import (
    takeout_project, takeout_gallery, takeout_tree, takeout_media_entry, takeout_manifest, export_limits, export_options,
)
from .reference_url_fields import (
    url64, unurl64, push_target,
)
from .reference_file_blocks import (
    zip_sums, file_sha256, project_parent_path, LinkDigest,
)
from .reference_desktop_view import (
    desktop_status, desktop_start, desktop_frame, desktop_input, desktop_clipboard,
)
from .reference_mcp_addresses import (
    argument_url,
)
from .reference_turn_material import (
    excerpt_guess, excerpt_actions, photo_ids, photo_index, active_summary_id, summary_error, builtin_text, builtin_specs, unknown_tool,
)
from .reference_account_view import (
    account_profile, profile_views, profile_defaults, account_sessions, account_project_names,
    account_computers, account_access, account_events,
)
from .reference_activity import scan_view, can_continue, translation_view, transcript_view, speech_view, speech_summary
from .reference_transcript_history import (
    transcript_edits, speaker_names, transcript_name, transcript_limits, legacy_transcript,
)
from .reference_mts import mts_method, mts_numbers, mts_lookup
from .reference_webdav import disk_parts, disk_child, disk_url, dav_resources, dav_kind, dav_text, dav_listing
from .reference_catalogues import catalogue_books, catalogue_trackers, catalogue_torrents, catalogue_query, catalogue_merge, catalogue_public, book_content
from .reference_gateway import gateway_message, deployment_failure, gateway_words, cleaner_refusal, cleaner_words, key_state, cleaner_layers, route_outcome
from .reference_turn_wire import response_head, bridge_refusal, turn_limits, turn_settings, turn_directories, turn_support, turn_choice
from .reference_machines import machine_card
from .reference_remote_files import TextPreview, folder_stats, folder_skills, bridge_bytes, upload_span
from .reference_queue import typical_seconds, card_status
from .reference_panel import history_job, chat_job, media_job
from .reference_chains import image_chain, video_chain, video_counts
from .reference_uploads import image_fields, audio_type, audio_fields, document_fields, thumbnail_size
from .reference_pdf import pdf_plan, pdf_preview, pdf_info, layer_text
from .reference_pdf_render import (
    pdf_translation_scale, pdf_translation_rect, spread_boxes, spread_crop, pdf_details, pdf_compress,
)
from .reference_scans import scan_numbers, layout_only, dark_scan, scan_contrast, blank_scan
from .reference_scan_jobs import (
    document_integer, scan_input, scan_waiting, scan_rows, scan_retry, scan_repeat, scan_text,
    scan_items, scan_short, scan_corrections, scan_mcp_text, scan_layer_lines,
)
from .reference_turn import system_messages, spec_tokens, excerpt_plan, skill_text, skill_message, chat_layer, knowledge_spec
from .reference_pending import pending_arguments, question_step, pending_step, expire_steps
from .reference_publication import share_inventory
from .reference_selection import Selection, html_block
from .reference_share_folders import (
    project_link_entries, project_link_logins, project_link_card, project_link_listing, project_members,
)
from .reference_document_request import document_formats, document_names, document_title
from .reference_event_feed import (
    receipt_response, without_overlay, bridge_sse, bridge_event_line,
    preview_directory, preview_fragment, preview_policy, preview_document,
)
from .reference_events import chat_id, project_path, bridge_event, completion_batch, event_place, event_card, check_cards, event_words
from .reference_workspace import event_time, agent_projects, project_status, project_last, update_status
from .reference_sessions import agent_chats, agent_activity, activity_titles
from .reference_cleaner_data import (
    cleaner_text_messages, cleaner_payload, cleaner_preview_fields, cleaner_event, cleaner_translation,
    cleaner_manual_status, cleaner_manual_chats, cleaner_manual_view,
)
from .reference_cli import cli_payload, cli_probe, cli_warning
from .reference_owui_send import owui_raster, owui_features, owui_tool_ids, owui_payload
from .reference_copies import copy_computers, copy_groups, copy_identity, copy_candidates, copy_catalog, copy_state
from .reference_excel import excel_row, sheet_text
from .reference_excel import write_sheet
from .reference_editions import slide_paths, slide_order, slide_notes, epub_pages, book_header, reading_text
from .reference_mail import sent_micros, attachment_folders, mail_text, mail_files
from .reference_mail_read import outlook_mail, mime_mail
from .reference_mail_forms import (email_address, smtp_port, smtp_public, smtp_fields, mail_invitation,
                                   mail_invitations, mail_login_notice)
from .reference_minutes import minutes_plan
from .reference_worker import worker_lines, worker_line, youtube_login, extraction_error, worker_output
from .reference_inputs import library_path, media_targets, download_profile, download_records, media_reserve, archive_limit
from .reference_samples import sample_range, sample_text, sample_plan, clean_wav
from .reference_creation import series_seeds, motion_prompt, face_graph
from .reference_counters import chat_stats, prior_dialog
from .reference_version_data import android_manifest, agent_zip_release, approved_digest, computer_details
from .reference_versions import dialog_files, session_versions, version_list, version_pair
from .reference_preferences import tool_names, mcp_patch, tool_state, media_source
from .reference_providers import (
    connection_view, connection_sections, moved_options, gateway_parameters, profile_models,
    profile_view, profile_values, saved_params, effort_params,
)
from .reference_attachments import valid_output, document_result, chat_previews, consent_view
from .reference_reply_word import reply_word
from .reference_visuals import ImageReferences
from .reference_storage import storage_path, storage_name, storage_size, file_timestamp, storage_entry, storage_listing, preview_kind, local_kind, stored_preview_kind, local_files
from .reference_personal_files import (
    personal_entry, personal_listing, personal_servers, personal_trash, personal_zip,
    personal_range, personal_upload, personal_preview_name, personal_preview_text, personal_link_card,
)
from .reference_snapshots import shared_changes, agent_messages, shared_message, shared_segments, shared_pages, shared_translation, original_translation
from .reference_search_results import exa_error, exa_results, exa_page, direct_page, ddgs_step
from .reference_video_results import yt_words, playlist_view, video_details, timed_track, youtube_result
from .reference_table_sources import table_documents, visible_tables, group_columns
from .reference_takeout import (
    takeout_settings, takeout_chat, takeout_images, takeout_videos, takeout_transcripts, takeout_scans,
    takeout_speeches, takeout_voices, takeout_translations, takeout_knowledge, takeout_code_chats,
    takeout_agent_events, takeout_security_events,
)
from .reference_manifest import mirror_entries, portable_entries, preview_exclusions
from .reference_manifest import WINDOWS_DEVICE, WINDOWS_BAD
from .reference_remote import terminal_links, clean_monitors, timeline_parts
from .reference_arguments import section_spec, restrict_tools, select_model, asr_options, media_arguments, check_bounds, history_view
from .reference_catalog import tool_name, catalog_prompt, catalog_inventory, result_files, uploaded_artifact
from .reference_dialogs import skill_mark, human_text, with_variants, message_view, cleaner_view
from .reference_directory_settings import ldap_fields, ldap_public, ldap_endpoint, https_public, https_error
from .reference_reasoning import reasoning_options, dialog_settings, dialog_attachments, model_probe, profile_suggestions
from .reference_requests import sane_text, sane_strings, memory_lines, part_arguments, part_request, continue_request, fit_result, tool_request
from .reference_notices import notice_text, push_fields, ntfy_fields, ntfy_settings, notice_screens, notice_muted, notice_prefs, notice_values
from .reference_office import slide_plan, sheet_plan, PackageNames, revision_plan
from .reference_office import revision_xml, slide_picture
from .reference_translation import office_part, run_edits, layout_unit, layout_srt, translation_batches
from .reference_translation_jobs import (
    translation_name, translation_normalize, translation_answer, translation_languages, translation_target,
    translation_terms, translation_glossary, translation_rows, translation_parts, translation_previews,
    translation_pairs, translation_context, translation_mcp, translation_values,
)
from .reference_workbook import workbook_parts, table_index, table_catalog, page_text
from .reference_workbook import write_workbook, write_csv_tables
from .reference_reading import word_content, join_fragments, photo_heads, joined_translation
from .reference_gallery import image_view, video_view, mcp_photo_metadata, mcp_photo_view, mcp_video_view, asked_prompt, upscale_size
from .reference_downloads import byte_range, job_metadata, download_view, download_page, download_limit, library_move
from .reference_calendar import relative_dates, calendar_days, day_codes, calendar_report
from .reference_services import rate_codes, rate_series, statement_rows, masked_fields, archive_results, book_results
from .reference_directory_data import (
    rate_snapshot, rate_history, mts_code, archive_books, archive_torrents, catalogue_categories, catalogue_quota,
    catalogue_expire, torrent_target, torrent_content, archive_book_path, catalogue_href,
)
from .reference_sources import web_table, web_page_text, youtube_path, prompt_additions
from .reference_web_inputs import (
    youtube_link, playlist_command, exa_search_request, exa_page_request, page_content_type, web_model_text, web_environment,
)
from .reference_localization import EnglishCatalog
from .reference_assets import static_imports, module_graph, effective_prompt
from .reference_backup_report import backup_report, backup_summary, rehearsal_issue, reconcile_report, manage_operation
from .reference_prompt_rules import prompt_version, prompt_history, prompt_fields, guide_name, guide_index, static_targets
from .reference_project_files import selected_files, project_listing, unsent_messages
from .reference_turn_input import turn_images, turn_attachments
from .reference_media_forms import check_style, check_kind, check_modes
from .reference_result_files import present_files
from .reference_totals import subtotal_report, strict_records, group_difference
from . import reference_owui as owui
from .reference_jobs import job_lists, job_history, job_window, gallery_jobs, speech_jobs, series_strengths, video_update
from .reference_job_panels import chat_panels, job_panels, video_transfer
from .reference_history import (
    refused_turns, sent_documents, excerpt_candidates, user_content, compose_history, summary_turns,
)
from .reference_hello import bridge_hello
from .reference_lookup import lookup_rows
from .reference_content import (
    plain_text, document_name, rename_document, guide_text, guide_headings, guide_topics,
    todo_items, question_card, public_step, web_asked, web_label, tool_history,
)
from .reference_analysis import table_conditions, table_entries, table_report, indexed_sheet, describe_table
from .reference_analysis import table_number, report_rows, report_settings
from .reference_admin_view import (
    admin_user, admin_users, admin_patch, admin_storage, admin_share, admin_allowlist, admin_policy, admin_policy_rows,
)
from .reference_export import export_parts, chat_markdown, archive_name, media_names, ArchiveNames, ZipDirectory
from .reference_page_images import (
    pdf_has_image, scan_scale, scan_photo_status, scan_mask, heading_crop, heading_size, pdf_picture_mode, pdf_picture,
)
from .reference_pages import (
    page_indices, pdf_tables, has_layer, scan_pages, scan_plan, scan_attachment, deskew_angle, scan_glyphs,
)
from .reference_computers import software, self_check, log_lines, computer_snapshot, agent_hits
from .reference_generation import (
    profile_params, thinking_mode, thinking_params, rejected_param, reported_params, sampling_catalog,
    stream_json, stream_choices, ToolCalls, text_calls, tool_excerpt, compact_tools,
)
from .reference_tool_models import (
    model_text, model_voices, model_api_id, model_operation, provider_profile, preset_items,
    cli_config_error, cli_profile, cli_android_profile, cli_catalog, cli_probe_content,
)
from .reference_models import (
    context_size, model_items, resolve_aliases, discovered_models, named_capabilities, metadata_capabilities,
    model_entry, configured_models, with_probes,
)
from .reference_speech import (
    speech_segments, labeled_segments, srt_segments, speech_turns, labeled_turns, edited_segments, speech_phrases,
    speech_parts, speech_language, transcript_srt, dub_cues, voiced_pcm, millis, subtitle_cues, render_srt,
    readability, reflow_subtitles, check_edits, apply_edits, transcript_text, minutes_outline,
)
from .reference_evidence import join_chunks, record_table, record_html, record_page
from .reference_templates import merge_rows, merge_name, template_edits, template_values, sheet_reports
from .reference_export import transcript_stamp, transcript_txt, transcript_word, transcript_captions, scan_sections
from .reference_retrieval import embedding_batch, rerank_scores, hit_references, knowledge_dates, knowledge_result
from .reference_knowledge_view import (
    knowledge_settings, knowledge_documents, knowledge_base, knowledge_visible, knowledge_pdf,
    knowledge_mask, knowledge_candidates, knowledge_hits, knowledge_subset, knowledge_snippets,
)
from .reference_recycle import recycle_items, recycle_storage
from .reference_translation_io import (
    scan_sample, scan_notice, unread_scan, subtitle_plan, subtitle_updates, glossary_pairs, translation_metadata,
    translation_request, scan_request, scan_response, TranslationStream,
)
from .reference_file_api import (
    file_catalog, file_arguments, file_rpc, python_inputs, python_result, face_job, face_output, file_collection,
)
from .reference_packages import check_package, fb2_entry, zip_entries, tar_contents
from .reference_document_input import zip_content, pdf_content, djvu_pages, vtt_to_srt, joined_files, file_source
from .reference_office_xml import word_xml, word_notes, office_edit, slide_sections, book_metadata, epub_sections, fb2_text, csv_sample
from .reference_office_pipeline import document_packet, document_reply, office_pairs, office_commands
from .reference_history_search import search_nfc, search_page, search_groups, search_items
from .reference_documents import (
    text_rows, object_rows,
    SPAN_MAX, table_grid, grid_texts, loose_table, md_plain, document_blocks, worksheet, grid_csv,
    word_transcript, word_pages, word_text, word_pairs, spot_lines, spot_blocks, pdf_flow, PdfFonts,
)
from .reference_project_tree import (
    project_name, available_project_name, project_import, project_preview, project_totals, project_index, project_reparent,
)
from .reference_discovery import (
    mcp_page, mcp_tool_valid, prompt_valid, mcp_prompt_text, mcp_resource_text, mcp_suggestions,
    mcp_offers, mcp_candidates, mcp_accepts_name, mcp_defaults,
)
from .reference_conversation import (
    conversation_title, edited_files, conversation_page, scan_groups, attachment_view, attachment_views,
    summary_boundary, summary_candidate, resumed_calls, tool_message, memory_entry, memory_target, knowledge_arguments,
)
from .reference_personas import (
    skill_rows, role_rows, role_copies, skill_defaults, skill_extension, skill_legacy,
)
from .reference_owui_flow import (
    owui_version, owui_account, owui_lists, owui_catalog, owui_options, owui_attachment, owui_answers,
    owui_snapshot, owui_silence, owui_frame, owui_release,
)
from .reference_streaming import (
    thought_fragment, stream_usage, accumulate_usage, reply_calls, tool_refusal, round_payload,
    compact_budget, offered_calls, part_offers, result_images, model_vision, chat_done, windows_cache,
    no_tools_cache,
)
from .reference_mcp_models import (
    section_card, section_candidates, section_declarations, mcp_model_modes, mcp_model_choices,
    mcp_model_parameters, mcp_image_budget, mcp_chat_options,
)
from .reference_mcp_delivery import (
    rpc_payload, rpc_initialized, mcp_contract_flags, mcp_output, copied_results, mcp_upload_ranges,
    mcp_run_arguments, mcp_speech_parts, mcp_job_initial, mcp_job_finish,
)
from .reference_project_catalog import (
    project_file_kind, project_breadcrumb, project_chat_matches, project_search_page, project_chat_folder,
    project_block, project_upload_headers, project_selection, project_trash_groups, project_trash_cards,
    project_archive_names,
)
from .reference_share_views import (
    conversation_links, share_card, share_encoded, share_comparison, share_history_page,
    share_history_image, shared_speech, shared_item,
)
from .reference_owui_events import (
    owui_idle, owui_session_id, owui_settle, owui_upload_mime, owui_file_headers, owui_event_stream,
)
from .reference_assistant_tools import (
    reply_markdown, reply_documents, reply_documents_step, project_commands, job_tool_request,
    job_tool_rows, library_command, part_rejected, knowledge_tool_result, skill_parts, skill_prefix,
    saved_summary, summary_fits, tool_positions, answered_cache,
)
from .reference_chat_sheet import (
    chat_subtotal, unique_pairs, review_records, review_table,
)
from .reference_dialog_rows import (
    dialog_list, message_parts, append_user, pending_scans, pending_table, draft_files, fork_references,
    turn_signature, turn_check, dialog_diff, observed_ratio, usage_budget,
)
from .reference_digests import (
    sha256_hex, sha256_bytes,
)
from .reference_response import (
    chat_event, chat_step, chat_end, chat_metrics, token_report, usage_detail, dialog_marks,
    reminder_plan, paused_turn, paused_view,
)
from .reference_dialog_output import (
    system_text, attachment_groups, dialog_card, knowledge_step, knowledge_prefix, model_windows,
    request_size, print_chat, print_file, export_stem, chat_archive_results, project_entries,
)
from .reference_chat import (
    chat_document, merge_content, edit_content, cap_images, photo_parts, model_usage, retain, safe_name,
    requested_name, leading_filename, alternate_fence, wrapped_files, answer_files, subtitle_track,
    video_clock, video_transcript, link_key, web_links, result_links,
)
from .reference_media_index import library_publish, library_change, library_archive, completed_downloads, media_disposition
from .reference_sections import (
    section_default, section_pair, checked_models, section_catalog, slot_models, section_fields, section_caps, card_jobs,
)
from .reference_media_broker import (
    download_url, download_proxy, proxy_address, download_cookies,
    broker_request, service_route, service_headers, proxy_headers,
)
from .reference_disk_archive import (
    disk_export, disk_failure, disk_link, disk_upload_length,
    disk_selection, DiskArchive, archive_ids, zip_time,
)
from .reference_media_control import (
    media_capabilities, media_sources, media_previews, media_release,
    media_limits, media_unavailable, resume_options, resume_job,
    download_script, converter_script, worker_environment, worker_services,
    track_inputs, output_files, worker_limit, download_failure,
)
from .reference_gallery_tasks import (
    photo_limit, photo_choice, photo_support, photo_status,
    photo_recovered, fit_brush, photo_request, photo_variations,
    image_step, video_step, photo_step, photo_result,
    video_request, video_profile, video_repeat, video_arguments,
    video_error, video_download, video_segment, video_poll,
    gallery_page, photo_current,
)
from .reference_job_activity import (
    activity_users, activity_waiting, activity_page, activity_answers,
    activity_media, activity_speech, activity_title,
)
from .reference_narration import (
    voice_card, voice_catalog, voice_details, voice_first,
    voice_default, speech_service_voice, speech_card, speech_outcome,
    speech_capacity, speech_options, speech_input, speech_queue,
    speech_filename, speech_ready, asr_tool_seconds, asr_language,
    dub_batches, dub_compact, dub_audible,
)
from .reference_media_inventory import (
    media_usage, media_unknown, media_pending, media_purged,
    media_archive_rows, media_headers, media_range, media_result_name,
    library_unclaimed, library_previous, library_legacy, library_plan,
    library_downloaded,
)
from .reference_media_retry import (
    download_urls, download_options, broker_target, broker_endpoint,
    broker_route, broker_services, broker_counts, media_admission,
    worker_disposition, worker_cleanup, DownloadAttempts,
)
from .reference_audio_pipeline import (
    dictation_fields, audio_command, audio_job_files, audio_copy,
    voice_probe, speech_sample_fields, dub_settings, dub_captions,
    dub_plan,
)
from .reference_photo_delivery import (
    picture_decode, photo_active, photo_busy, photo_validation,
    photo_model, photo_release, photo_released, photo_transport,
    photo_text_request, photo_begin, photo_stopped, photo_settle,
    photo_finished, video_sequence, video_refusal,
)
from .reference_media_completion import service_urls, finished_outputs, finish_media, result_archive, media_details
from .reference_reader import web_specs, web_request, read_limit, ddgs_results, research_text, subtitle_request, html_source
from .reference_photo import (
    source_chain, visible_chain,
    photo_expired, photo_series, photo_slots, photo_payload, photo_description, photo_text, photo_text_jobs,
)
from .reference_media_gateway import diarizes, asr_plan, tts_plan, video_form, video_identifier, video_candidates, video_initial
from .reference_audio_jobs import check_audio_job, recording_parts, recording_turns, recording_result, dub_line, dub_timing
from .reference_media import (
    START, STEP, DONE, TransferProgress, cut_ranges, probe_seconds, validate_dub, voiceover, audio_plan, track_duration,
    track_percent, merge_percent, download_event, track_commands, library_usage, library_sources,
    library_children, library_selected, download_config, edit_config, download_ranges, progress_args,
)
from .reference_mirror_plan import (
    mirror_revised, mirror_bytes, mirror_result, mirror_chunk_bytes, mirror_confirmed, mirror_union,
)
from .reference_mirrors import (
    mirror_plan, mirror_selection, source_state, next_baseline, MirrorBatches, merge_versions,
    grown_versions, held_versions,
)
from .reference_mcp import (
    mcp_features, mcp_file_item, mcp_state, mcp_jobs, mcp_first_text, mcp_result_text, mcp_artifacts, mcp_chat_reply,
    clean_instructions, mcp_instructions, knowledge_text, mcp_confirmation, mcp_hints, confirm_needed,
    mcp_effective, upload_hint, mcp_card,
    valid_model_id, model_catalog, declared_models, service_models, chat_sampling, chat_message_limit,
    chat_text_layout, fit_chat_text, thinking_field, chat_controls, chat_attachments, field_limits,
)


def pack(values, norm):
    if not values or not math.isfinite(norm) or norm <= 0 or not all(type(v) in (int, float) and math.isfinite(v) for v in values):
        raise ValueError("shape")
    return array("f", (v / norm for v in values)).tobytes()


def nearest(query: bytes, rows, limit) -> list[int]:
    """Держим в памяти только запрошенное число лучших совпадений."""
    q = array("f")
    q.frombytes(query)
    def scores():
        for chunk_id, raw in rows:
            v = array("f")
            v.frombytes(raw)
            if len(v) == len(q):
                yield sum(map(operator.mul, q, v)), chunk_id
    return [chunk_id for _, chunk_id in heapq.nlargest(limit, scores())]


def fuse(rankings, k, limit):
    fused = {}
    for ranked in rankings:
        for rank, chunk_id in enumerate(ranked):
            fused[chunk_id] = fused.get(chunk_id, 0.0) + 1 / (k + rank + 1)
    return sorted(fused.items(), key=lambda item: item[1], reverse=True)[:limit]


def chunks(text: str, size, overlap) -> list[str]:
    """Куски по size, соседние перекрываются на overlap; вместе (без перекрытий) — весь текст."""
    if size <= overlap:
        raise ValueError("overlap")
    out, start = [], 0
    while start < len(text):
        end = min(start + size, len(text))
        out.append(text[start:end])
        if end == len(text):
            break
        start = end - overlap
    return out


WORD = re.compile(r"[^\W_]+")


def fts_query(text, limit, knowledge):
    clean = text.replace("ё", "е").replace("Ё", "Е")
    if knowledge:
        words = dict.fromkeys(w for w in WORD.findall(clean) if len(w) > 1)
        return " OR ".join(f'"{w}"*' for w in list(words)[:limit])
    clauses = []
    end = 0
    for phrase in re.finditer(r'"([^"]*)"', clean):
        clauses.extend(f'"{word}"*' for word in WORD.findall(clean[end:phrase.start()]))
        if tokens := WORD.findall(phrase[1]):
            clauses.append('"' + " ".join(tokens) + '"')
        end = phrase.end()
    clauses.extend(f'"{word}"*' for word in WORD.findall(clean[end:]))
    return " AND ".join(clauses[:limit])

_SENTENCE = re.compile(r"(?<=[.!?…])\s+|(?<=[。！？])\s*")
_CUTS = (re.compile(r"\n\s*\n"), re.compile(r"(?<=</tr>)\s*", re.I), re.compile(r"\n"), _SENTENCE, re.compile(r"\s+"))
_GROW = (0, 2)
_NUMBERED = re.compile(r"\s*\[(\d+)\]\s?(.*)")
_LINES = re.compile(r"\s*\n\s*")


def _cuts(text: str, level: int):
    """(начало, конец) разрезов уровня; абзац и перевод строки — со всеми пробельными вокруг."""
    if level not in _GROW:
        yield from (m.span() for m in _CUTS[level].finditer(text))
        return
    pos = 0
    while (m := _CUTS[level].search(text, pos)) is not None:
        start, end = m.span()
        while start > pos and text[start - 1].isspace():
            start -= 1
        while end < len(text) and text[end].isspace():
            end += 1
        yield start, end
        pos = end


def _atoms(text: str, limit: int, level: int = 0) -> list[list[str]]:
    """Части текста не длиннее limit, каждая — [часть, разделитель после]: разрез по границам уровня
    `_CUTS[level]`, слишком длинная часть — следующим уровнем, после последнего — жёстко."""
    if len(text) <= limit:
        return [[text, ""]]
    if level == len(_CUTS):
        return [[text[i:i + limit], ""] for i in range(0, len(text), limit)]
    out, pos = [], 0
    for start, end in _cuts(text, level):
        out += _atoms(text[pos:start], limit, level + 1)
        out[-1][1] = text[start:end]
        pos = end
    tail = text[pos:]            # пусто — разрез без пробельных после «。» в самом конце
    return out + _atoms(tail, limit, level + 1) if tail else out


def split_translation(text: str, limit: int) -> list[tuple[str, str]]:
    """Куски текста после `normalize` — (кусок, разделитель после): соседние части пакуются, пока кусок
    не длиннее limit. Края кусков — не пробельные (их несут разделители), склейка — исходный текст."""
    if not text:
        return []
    chunks: list[list[str]] = []
    for part, sep in _atoms(text, limit):
        if chunks and len(chunks[-1][0]) + len(chunks[-1][1]) + len(part) <= limit:
            chunks[-1] = [chunks[-1][0] + chunks[-1][1] + part, sep]
        else:
            chunks.append([part, sep])
    return [(c, s) for c, s in chunks]


def glossary_indices(text, keys, stem):
    return [i for i, key in enumerate(keys) if key and re.search(
        rf"(?<!\w){re.escape(key)}" + ("" if len(key) >= stem else r"(?!\w)"), text)]


def _starts(text: str) -> list[int]:
    """Начала предложений текста без пробельных снаружи (разрезы — как у `split`)."""
    return [0] + [m.end() for m in _SENTENCE.finditer(text) if m.end() < len(text)]


def translation_tail(text: str, limit, count) -> str:
    """Контекст следующего куска: последние count предложений перевода, не длиннее limit;
    длиннее и одно — его конец с начала слова."""
    text = text.strip()
    for start in _starts(text)[-count:]:
        if len(text) - start <= limit:
            return text[start:].strip()
    end = text[-limit:]
    space = re.search(r"\s", end)
    return end[space.end():].strip() if space is not None and end[space.end():].strip() else end


def repeats(previous: str, text: str) -> bool:
    """Исходник куска начинается тем же предложением, каким кончился предыдущий (припев, повтор строки): его
    перевод вправе начаться концом прежнего перевода, и снять «повтор контекста» значило бы потерять текст —
    такому куску контекст не дают."""
    previous, text = previous.strip(), text.strip()
    if not previous or not text:
        return False
    last = previous[_starts(previous)[-1]:].strip()
    starts = _starts(text)
    first = text[:starts[1]] if len(starts) > 1 else text
    return first.strip() == last


def numbered(fragments: list[str]) -> str:
    """Фрагменты снимка строками «[n] текст»; переносы внутри фрагмента — пробелом."""
    return "\n".join(f"[{n}] " + _LINES.sub(" ", f.strip()) for n, f in enumerate(fragments, 1))


def parse_numbered(answer: str, count: int) -> "list[str] | None":
    """Переводы фрагментов по номерам 1…count. Строка без номера между номерами — продолжение предыдущего
    фрагмента (модель перенесла), до первого номера — пропускается, после последнего — None: это скорее
    примечание модели, чем перенос, и на снимок его не наложить. Номер дважды, лишний, пропущенный или пустой
    перевод — None."""
    found: dict[int, str] = {}
    current, tail = None, False
    for line in answer.splitlines():
        m = _NUMBERED.fullmatch(line)
        if m is not None:
            current, tail = int(m.group(1)), False
            if current in found:
                return None
            found[current] = m.group(2).strip()
        elif current is not None and line.strip():
            found[current] = f"{found[current]} {line.strip()}".strip()
            tail = True
    if tail or set(found) != set(range(1, count + 1)) or not all(found.values()):
        return None
    return [found[n] for n in range(1, count + 1)]

_LINE_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_WORD = re.compile(r"(?<![^\s(«])[^\W\d_]{4,}(?=[\s,!?;:)»]|\.(?:\s|$)|$)")
_PROTECTED = re.compile(r"[<>{}\[\]`|$@\\/_*=:#~]")
_MARKERS = re.compile(r"^\s*(?:[-+>#]|\d+\.)\s", re.M)
_LOOKALIKE = str.maketrans("aceopxy", "асеорху")
_CYRILLIC = re.compile(r"[а-яё]")
_LATIN = re.compile(r"[a-z]")
_CYR_WORD = re.compile(r"(?<!\w)[А-Яа-яЁё]{4,}(?!\w)")


def garbled_chars(text: str) -> int:
    return text.count("(cid:") + sum(c == "\ufffd" or unicodedata.category(c) == "Co" for c in text)


def repeated(text: str) -> bool:
    """Узкий случай Translate: 8 одинаковых соседних строк от 12 знаков."""
    for line, run in groupby(map(str.strip, text.splitlines())):
        if len(line) >= 12 and sum(c.isalnum() for c in line) >= 6 and sum(1 for _ in run) >= 8:
            return True
    return False


def alnum_count(text):
    return sum(c.isalnum() for c in text)


def preserves_lines(original, candidate):
    lines = iter(candidate.splitlines())
    return all(any(line == expected for line in lines)
               for expected in original.splitlines() if expected.strip())


def correct_heading(title, crop):
    first = list(_CYR_WORD.finditer(title))
    original = tuple(word[0] for word in first)
    words = list(_CYR_WORD.finditer(crop))
    changes = set()
    for i in range(len(words) - len(original) + 1):
        span = words[i:i + len(original)]
        if not all(crop[left.end():right.start()].isspace() for left, right in zip(span, span[1:])):
            continue
        seen = tuple(word[0].upper() for word in span)
        diff = [k for k, (a, b) in enumerate(zip(original, seen)) if a != b]
        if not diff:
            return None  # вырезка подтвердила исходное чтение
        if len(diff) == 1:
            k = diff[0]
            a, b = original[k], seen[k]
            if len(a) == len(b) and sum(x != y for x, y in zip(a, b)) == 1:
                changes.add((k, b))
    if len(changes) != 1:
        return None
    k, replacement = changes.pop()
    word = first[k]
    return title[:word.start()] + replacement + title[word.end():]


def _plain_lines(text: str):
    fence = None
    for index, line in enumerate(text.splitlines(keepends=True)):
        marker = _LINE_FENCE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = None
        elif marker:
            fence = marker[1]
        elif not (_PROTECTED.search(line) or _MARKERS.match(line) or line.startswith(("    ", "\t"))):
            yield index, line


def _variant(word: str) -> str:
    if len(_LATIN.findall(word)) != 1 or len(_CYRILLIC.findall(word)) != len(word) - 1:
        return word
    return word.translate(_LOOKALIKE)


def suspect_words(text):
    return any(_variant(m[0]) != m[0] for _, line in _plain_lines(text) for m in _WORD.finditer(line))


def reconcile(pages: dict[int, str], targets: set[int]) -> dict[int, str]:
    """Сверить свежие страницы с двумя другими версиями той же строки.

    Меняется одна визуально похожая строчная буква в слове обычного текста.
    Реквизиты, разметка, имена с заглавной и строки без двух свидетелей остаются посимвольно прежними.
    """
    if len(pages) < 3:
        return {}
    page_lines = {n: {line.strip() for _, line in _plain_lines(text)} for n, text in pages.items()}
    witnesses = Counter(line for lines in page_lines.values() for line in lines)
    result = {}
    for n in targets:
        text = pages[n]
        lines = text.splitlines(keepends=True)
        own = page_lines[n]
        for index, line in _plain_lines(text):
            candidate = _WORD.sub(lambda m: _variant(m[0]), line)
            if candidate != line and witnesses[candidate.strip()] - (candidate.strip() in own) >= 2:
                lines[index] = candidate
        corrected = "".join(lines)
        if corrected != text:
            result[n] = corrected
    return result

MARK = re.compile(r"(?i)\b(срок\w*|дедлайн|выполнить до|до|deadline|due)\b")
MEETING = re.compile(r"(?i)встреч|совещани|протокол|заседани|meeting")
DATE = re.compile(r"\b(?:\d{4}-\d\d-\d\d|\d{1,2}[./]\d{1,2}[./]\d{4})\b")
SHEET_ROW = re.compile(r"^(.+?) \[(\d+)] (.*)$")


def table_day(value):
    from datetime import datetime
    text = str(value).strip().split(" ", 1)[0].split("T", 1)[0]
    for pattern in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            value = datetime.strptime(text, pattern)
            return value.year, value.month, value.day
        except ValueError:
            pass
    return None


def dated(line):
    from datetime import date
    match = DATE.search(line)
    if match:
        try:
            value = match[0]
            if "-" in value:
                return date.fromisoformat(value).timetuple()[:3]
            d, m, y = map(int, re.split("[./]", value))
            return date(y, m, d).timetuple()[:3]
        except ValueError:
            pass
    return None


def record_hits(text, folded, term, limit):
    found = [(i, pos, line) for i, (line, lower) in enumerate(zip(text.splitlines(), (folded or text).splitlines()))
             if (pos := lower.find(term)) >= 0]
    return len(found), found[:limit]


def record_dates(name, text, folded, deadlines, who, term):
    dates = []
    lines = text.splitlines()
    lower = folded.splitlines() if deadlines and folded else []
    meeting = MEETING.search(name)
    columns = {}
    for i, line in enumerate(lines):
        date_source = line
        sheet = SHEET_ROW.match(line) if name.lower().endswith(".xlsx") else None
        if sheet:
            cells = sheet[3].split("\t")
            label = MARK if deadlines else MEETING
            if sheet[1] not in columns:
                columns[sheet[1]] = next((j for j, cell in enumerate(cells) if label.search(cell)), None)
            col = columns[sheet[1]]
            if col is not None and col < len(cells):
                date_source = cells[col]
                if not deadlines and not dated(date_source):
                    date_source = line
        if deadlines:
            if folded and (i >= len(lower) or who not in lower[i] or term not in lower[i]):
                continue
            if not MARK.search(line) and date_source == line:
                continue
            if marker := MARK.search(date_source):
                date_source = date_source[marker.end():] if dated(date_source[marker.end():]) else date_source
        elif not (MEETING.search(line) or (meeting and i < 4 and not MARK.search(line))
                  or (sheet and columns.get(sheet[1]) is not None)):
            continue
        day = dated(date_source) or (dated(name) if i == 0 else None)
        if day:
            dates.append((i, day, line))
    return dates


def filter_rows(rows, tests, number):
    def match(row):
        for col, op, target in tests:
            value = row[col] if col < len(row) else ""
            if op.startswith("date"):
                value = table_day(value)
            elif op.startswith("number"):
                value = number(value)
            else:
                value = value.strip().casefold()
            if (value is None or (op == "eq" and value != target) or (op == "ne" and value == target)
                    or (op == "contains" and target not in value) or (op == "not_contains" and target in value)
                    or (op == "number_gt" and value <= target) or (op == "number_lt" and value >= target)
                    or (op in ("number_gte", "date_from") and value < target)
                    or (op in ("number_lte", "date_to") and value > target)):
                return False
        return True
    return [i for i, row in enumerate(rows) if match(row)]


def groups(rows, by):
    grouped = {}
    for i, row in enumerate(rows):
        key = tuple(row[j] if j < len(row) and row[j] else "—" for j in by)
        grouped.setdefault(key, []).append(i)
    return [(list(key), indices) for key, indices in grouped.items()]


def sheet_rows(text, sheet):
    sheets = {}
    for line in text.splitlines():
        if match := SHEET_ROW.match(line):
            sheets.setdefault(match[1], []).append((int(match[2]), match[3].split("\t")))
    names = list(sheets)
    return names, sheets[names[sheet-1]] if 1 <= sheet <= len(names) else []


def message_size(messages):
    chars, pics, plain = 0, 0, True
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    chars += len(part.get("text") or "")
                else:
                    plain = False
                    if isinstance(part, dict) and part.get("type") == "image_url":
                        pics += 1
        for tc in message.get("tool_calls") or []:
            chars += len((tc.get("function") or {}).get("arguments") or "")
    return chars, pics, plain


def summary_transcript(messages):
    parts = []
    for item in messages:
        content = item["content"]
        if isinstance(content, list):
            content = "\n".join(p["text"] if p["type"] == "text" else "[image]" for p in content)
        parts.append(f'{item["role"]}: {content}')
    return "\n\n".join(parts)


def text_parts(lengths, stride, count):
    if not stride:
        return None
    needed = sum(max(1, (size + stride - 1) // stride) for size in lengths)
    return needed if needed <= count else None


def frame_within_budget(text, limit):
    return text.count(",") + text.count("[") + text.count("{") <= limit


def mp3_offset(head):
    if len(head) == 10 and head[:3] == b"ID3":
        return 10 + sum((b & 0x7F) << s for b, s in zip(head[6:10], (21, 14, 7, 0))) + (10 if head[5] & 0x10 else 0)
    return 0


def mp3_header(data):
    for i in range(len(data) - 3):
        if data[i] == 0xFF and data[i + 1] & 0xE0 == 0xE0:
            version, layer, rate = (data[i + 1] >> 3) & 3, (data[i + 1] >> 1) & 3, (data[i + 2] >> 2) & 3
            if version != 1 and layer and rate != 3 and data[i + 2] >> 4 != 15:
                return version, layer, rate, data[i + 3] >> 6 == 3
    return None


def rpc_json(data, max_depth):
    result = json.loads(data)
    pending = [(result, 0)]
    while pending:
        item, depth = pending.pop()
        if isinstance(item, (list, dict)) and item:
            if depth >= max_depth:
                raise RecursionError("JSON")
            children = item.values() if isinstance(item, dict) else item
            pending.extend((child, depth + 1) for child in children if isinstance(child, (dict, list)))
    return result


class Events:
    def __init__(self):
        self.data = bytearray()
        self.cr = False
        self.seen = 0

    def feed(self, chunk):
        if not chunk:
            return []
        if self.cr and chunk.startswith(b"\n"):
            chunk = chunk[1:]
        self.cr = chunk.endswith(b"\r")
        self.data.extend(chunk.replace(b"\r\n", b"\n").replace(b"\r", b"\n"))
        events = []
        while True:
            end = self.data.find(b"\n\n", max(self.seen - 1, 0))
            if end < 0:
                self.seen = len(self.data)
                return events
            event = bytes(self.data[:end])
            del self.data[:end + 2]
            self.seen = 0
            raw = b"\n".join(line[5:].lstrip(b" ") for line in event.split(b"\n") if line.startswith(b"data:"))
            if raw:
                events.append(raw)


_END = object()


def _json_float(v: float) -> str:
    """Число с точкой, как у `json.dumps` (allow_nan)."""
    if v != v:
        return "NaN"
    if v in (float("inf"), float("-inf")):
        return "Infinity" if v > 0 else "-Infinity"
    return float.__repr__(v)


def json_head(value, room: int) -> str:
    """Начало `json.dumps(value, ensure_ascii=True)` не длиннее `room` знаков без сериализации остального. Обход —
    своим стеком, а не рекурсией (`structuredContent` любой глубины: `[[[…]]]` глубже предела рекурсии Python не
    роняет ход), и ленивый: каждый пройденный элемент даёт хотя бы знак, поэтому работа — не больше `room` шагов;
    строки и ключи режутся до `room` знаков заранее (знак даёт до 6 знаков JSON)."""
    if room <= 0:
        return ""
    encode = json.encoder.encode_basestring_ascii

    def scalar(v) -> str:
        if isinstance(v, str):
            return encode(v[:room])
        if v is None:
            return "null"
        if v is True:
            return "true"
        if v is False:
            return "false"
        if isinstance(v, int):
            return int.__repr__(v)
        if isinstance(v, float):
            return _json_float(v)
        raise TypeError(f"Object of type {type(v).__name__} is not JSON serializable")

    def key(k) -> str:
        if isinstance(k, str):
            return encode(k[:room])
        if isinstance(k, float):
            return encode(_json_float(k))
        if k is True or k is False or k is None:
            return f'"{scalar(k)}"'
        if isinstance(k, int):
            return f'"{int.__repr__(k)}"'
        raise TypeError(f"keys must be str, int, float, bool or None, not {type(k).__name__}")

    parts, size = [], 0

    def full(piece: str) -> bool:
        nonlocal size
        parts.append(piece)
        size += len(piece)
        return size >= room

    stack = []                           # [итератор, словарь?, первый элемент?]
    item, fresh = value, True
    while True:
        if fresh:
            if isinstance(item, (list, tuple)):
                stop = full("[")
                stack.append([iter(item), False, True])
            elif isinstance(item, dict):
                stop = full("{")
                stack.append([iter(item.items()), True, True])
            else:
                stop = full(scalar(item))
            if stop:
                break
        if not stack:
            break
        frame = stack[-1]
        nxt = next(frame[0], _END)
        if nxt is _END:
            stack.pop()
            if full("}" if frame[1] else "]"):
                break
            fresh = False
            continue
        sep = "" if frame[2] else ", "
        frame[2] = False
        if frame[1]:
            k, item = nxt
            stop = full(sep + key(k) + ": ")
        else:
            item = nxt
            stop = bool(sep) and full(sep)
        if stop:
            break
        fresh = True
    return "".join(parts)[:room]


_CONTEXT_TAG = re.compile(r"</?previous_translation>", re.I)
_GLOSSARY_TAG = re.compile(r"</?(?:glossary|previous_translation)>", re.I)   # и рамку контекста — не подделать
_FENCE = re.compile(r"\s*```[^\n`]*\n(.*?)\n?```\s*", re.S)


def translation_untagged(text, glossary):
    tag = _GLOSSARY_TAG if glossary else _CONTEXT_TAG
    while (cleaned := tag.sub("", text)) != text:
        text = cleaned
    return text


def without_echo(answer: str, context: str) -> str:
    """Перевод без повтора контекста: модель, что начала ответ с него и продолжила, его повторила, а не перевела.
    Ответ, равный контексту целиком, — перевод как есть (совпал с концом прежнего)."""
    context = context.strip()
    if context and answer.startswith(context) and answer[len(context):].strip():
        return answer[len(context):].strip()
    return answer


def unwrap_translation(answer: str, source: str) -> str:
    """Ответ целиком в одной ограде ``` — её содержимое, если исходник сам не начинается оградой: модели
    иногда заворачивают перевод в код, хотя код им не давали."""
    m = _FENCE.fullmatch(answer)
    if m is None or "```" in m.group(1) or source.lstrip().startswith("```"):
        return answer
    return m.group(1)


def language_code(content, langs) -> "str | None":
    """Код языка в ответе: ответ — только код, иначе последнее двухбуквенное слово из langs («It is English
    (en)» — en, а не it)."""
    content = content.strip().lower()
    m = re.fullmatch(r"\W*([a-z]{2})\W*", content)
    if m is not None and m.group(1) in langs:
        return m.group(1)
    codes = [w for w in re.findall(r"\b[a-z]{2}\b", content) if w in langs]
    return codes[-1] if codes else None


def estimate_tokens(messages, ratio):
    chars, pics, _ = message_size(messages)
    return math.ceil(chars / ratio) + 1000 * pics


def history_end(messages: list[dict]) -> int:
    """Индекс запроса пользователя, который должен остаться целиком."""
    return next((i for i in range(len(messages) - 1, -1, -1) if messages[i]["role"] == "user"), 0)


def summary_plan(turns, limit, rate, layout, seed, budget):
    reserve, tokens, note, ending, rounds, min_rate = budget

    def batch_size(ratio):
        return int((limit - reserve - tokens - math.ceil(note / ratio)) * ratio) - ending

    transcript = summary_transcript(turns)
    batch = batch_size(rate)
    plain, part, count = layout
    framing = len("Summary so far:\n\n\nTranscript:\n") + ending
    if plain is not None and len(transcript) <= batch and len(transcript) + seed + framing <= plain:
        return transcript, batch
    head = max(seed, int(tokens * rate)) + framing
    if plain is not None and batch + head > plain:
        capacity = max(plain, part * count if part is not None else (batch + head if count else 0))
        batch = min(batch_size(min(rate, min_rate)), capacity - head)
    return (transcript, batch) if batch > 0 and len(transcript) <= batch * rounds else None


NUMBER = re.compile(r"[+-]?(?:[0-9]{1,24}(?:\.[0-9]{1,12})?|\.[0-9]{1,12})")


def subtotals(reader, header, column, groups, where, subtract):
    sums, count = {}, 0
    with localcontext() as ctx:
        ctx.prec = 48  # 24 integer + 12 fractional digits and at most MAX_CHARS input rows.
        for line in reader:
            if not line:
                continue
            if len(line) != len(header):
                raise ValueError("В исходной таблице строка другой ширины.")
            row = dict(zip(header, line))
            added = all(row[k] == v for k, v in where.items())
            deducted = subtract is not None and all(row[k] == v for k, v in subtract.items())
            if added and deducted:
                raise ValueError("Проверьте имена столбцов, группы и условия отбора.")
            if not added and not deducted:
                continue
            value = row[column].strip()
            if not NUMBER.fullmatch(value):
                raise ValueError("В выбранном столбце есть значение, которое нельзя точно сложить.")
            key = tuple(row[k] for k in groups)
            amount = Decimal(value)
            sums[key] = sums.get(key, 0) + (-amount if deducted else amount)
            count += 1
            if len(sums) > 100:
                raise ValueError("Уточните фильтр: получилось больше 100 групп.")
        items = [{"key": key, "sum": format(v, "f")} for key, v in sums.items()]
        return count, items, format(sum(sums.values(), Decimal(0)), "f")


def audit_rows(rows, updates, key, column, group, where):
    columns = list(rows[0])
    by_key, changes, duplicates, unknown = {}, [], set(), []
    for row in rows:
        if set(row) != set(columns) or not row[key]:
            raise ValueError
        if row[key] in by_key:
            duplicates.add(row[key])
        by_key[row[key]] = row
    seen = set()
    for patch in updates:
        if not patch.get(key) or not set(patch).issubset(columns):
            raise ValueError
        ident = patch[key]
        if ident in seen:
            duplicates.add(ident)
        seen.add(ident)
        if ident not in by_key:
            unknown.append(ident)
        elif ident not in duplicates:
            original = by_key[ident]
            changes.append({"id": ident, "before": original, "after": original | patch})
            by_key[ident] = original | patch
    result = {"changes": changes, "duplicates": sorted(duplicates), "unmatched": unknown}
    if duplicates or unknown:
        return result

    def totals(items):
        data = [[row[k] for k in columns] for row in items]
        count, values, total = subtotals(data, columns, column, [group], where, None)
        return {"groups": {g["key"][0]: g["sum"] for g in values}, "total": total,
                "matched_rows": count, "total_rows": len(items)}

    def selected(items):
        return {row[key] for row in items if all(row[k] == v for k, v in where.items())}

    before, after = selected(rows), selected(by_key.values())
    result.update(before=totals(rows), after=totals(by_key.values()),
                  selection={"added": sorted(after - before), "removed": sorted(before - after)})
    return result


def column_stats(values, number):
    nonempty = [s for s in values if s is not None and str(s).strip()]
    result = {"missing": len(values) - len(nonempty), "type": "text"}
    if nonempty:
        numeric = [number(s) for s in nonempty]
        if None not in numeric:
            result.update(type="number", min=str(min(numeric)), max=str(max(numeric)),
                          mean=str(sum(numeric) / len(numeric)), median=str(median(numeric)), sum=str(sum(numeric)))
        elif all(table_day(s) for s in nonempty):
            result["type"] = "date"
    return result


def aggregate(values, operation, number):
    if operation == "count":
        return len(values)
    nums = [number(value) for value in values if value is not None and str(value).strip()]
    if None in nums:
        raise ValueError("в выбранном столбце есть нечисловое значение")
    if operation == "sum":
        return sum(nums)
    if not nums:
        return None
    return {"mean": lambda ns: sum(ns) / len(ns), "median": median, "min": min, "max": max}[operation](nums)


def report_groups(rows, by, measures, agg, number):
    skipped, examples, result = 0, [], []
    for key, part in groups(rows, by):
        totals = []
        for i in measures:
            values = []
            for r in part:
                value = rows[r][i]
                if agg != "count" and value is not None and str(value).strip() and number(value) is None:
                    skipped += 1
                    if len(examples) < 5:
                        examples.append(str(value)[:80])
                else:
                    values.append(value)
            totals.append(aggregate(values, agg, number))
        result.append([*key, *(totals or [len(part)])])
    return result, skipped, examples


def sheet_page(selected, indices, page, bounds, col):
    result = {}
    marks = {"+", "1", "✓", "✔", "да", "yes", "x", "х", "true"}

    def checks(values):
        return sum(s.strip().casefold() in marks for s in values[bounds[0]:bounds[1]])

    if col is not None:
        totals = {}
        for pos in indices:
            i, cells = selected[pos]
            count = checks(cells)
            if count:
                name = (cells[col].strip() if col < len(cells) else "") or "—"
                info = totals.setdefault(name, {"checks": 0, "rows": []})
                info["checks"] += count
                info["rows"].append(i)
        result["assignees"] = totals
    rows = []
    start = (page - 1) * 50
    for pos in indices[start:start + 50]:
        i, values = selected[pos]
        item = {"number": i, "cells": values}
        if bounds:
            item["checks"] = checks(values)
        rows.append(item)
    return dict(result, rows=rows, total=len(indices))


#: версии, замороженные браузерами в User-Agent: любой Mac — «Mac OS X 10_15_7» (Firefox — 10.15), iOS и iPadOS 26
#: и новее — «OS 18_6». Число ничего не говорит — показывается только имя ОС.
FROZEN = {"macOS": {"10.15", "10.15.7"}, "iOS": {"18.6"}, "iPadOS": {"18.6"}}


def _ua_version(value: str) -> str:
    return re.sub(r"(?:\.0)+$", "", value.replace("_", "."))


def _os(name: str, match) -> str:
    version = _ua_version(match[1])[:32] if match else ""
    return f"{name} {version}" if version and version not in FROZEN.get(name, ()) else name


def session_device(user_agent: str | None) -> tuple[str | None, str | None, str | None]:
    """Браузер, ОС, доступная модель. Неизвестное — None, исходная строка не возвращается."""
    ua = (user_agent or "")[:2048]
    browser = os = model = None
    # Производные Chromium и iOS-браузеры — раньше Chrome/Safari, чьи токены тоже есть в их UA.
    for name, pattern in (
        ("Edge", r"(?:Edg|EdgA|EdgiOS)/([\d.]+)"),
        ("Opera", r"(?:OPR|OPiOS)/([\d.]+)"),
        ("Яндекс Браузер", r"YaBrowser/([\d.]+)"),
        ("Samsung Internet", r"SamsungBrowser/([\d.]+)"),
        ("Firefox", r"(?:Firefox|FxiOS)/([\d.]+)"),
        ("Chrome", r"(?:Chrome|CriOS)/([\d.]+)"),
        ("Safari", r"Version/([\d.]+).*Safari/"),
    ):
        match = re.search(pattern, ua)
        if match:
            browser = f"{name} {_ua_version(match[1])[:32]}"
            break
    if "iPhone" in ua or "iPad" in ua or "iPod" in ua or ("Macintosh" in ua and "Mobile/" in ua):
        model = "iPad" if "iPad" in ua or "Macintosh" in ua else "iPod" if "iPod" in ua else "iPhone"
        match = re.search(r"(?:CPU(?: iPhone)? OS|iPhone OS) ([\d_]+)", ua)
        os = _os("iPadOS" if model == "iPad" else "iOS", match)
    elif "Android" in ua:
        match = re.search(r"Android[ /]([\d.]+)", ua)
        # Chromium с сокращённым UA сообщает фиксированные Android 10 и модель K.
        reduced = bool(re.search(r"Android 10; K\)", ua))
        os = "Android" + (f" {_ua_version(match[1])[:32]}" if match and not reduced else "")
        match = re.search(r"Android[^;)]*;([^)]*)\)", ua)
        if match:
            parts = [p.strip().split(" Build/", 1)[0] for p in match[1].split(";")]
            parts = [p for p in parts if p and p not in {"K", "wv", "U", "Mobile"}
                     and not re.fullmatch(r"[a-z]{2}(?:[-_][A-Z]{2})?", p)]
            if parts:
                model = "".join(c for c in parts[-1] if c.isprintable())[:100] or None
    elif "Windows" in ua:
        match = re.search(r"Windows NT ([\d.]+)", ua)
        version = {"10.0": "10/11", "6.3": "8.1", "6.2": "8", "6.1": "7"}.get(match[1]) if match else None
        os = "Windows" + (f" {version}" if version else "")
    elif "CrOS" in ua:
        os = "ChromeOS"
    elif "Macintosh" in ua or "Mac OS X" in ua:
        match = re.search(r"Mac OS X ([\d_]+)", ua)
        os = _os("macOS", match)
    elif "Linux" in ua:
        os = "Linux"
    return browser, os, model


_TAG = re.compile(r"<[/!?a-zA-Z][^>\n]{0,2000}>")
_MARKDOWN_IMAGE = re.compile(r"!\[[^\]\n]{0,500}\]\([^\)\n]{0,2000}\)")
_OCR_FENCE = re.compile(r"(`{3,}|~{3,})[ \t]*(markdown|md|json)?", re.I)
_OCR_HEADING = re.compile(r"\A(?:#{1,6}[ \t]+|\*\*|<h[1-6]>)?"
                      r"([А-ЯЁ]{4,}(?:(?:[ \t]+|[ \t]*\n[ \t]*)[А-ЯЁ]{4,}){3})(?!\w)")


def unwrap_ocr(text: str, layout: bool) -> str:
    """Снять обёртку с ответов вида ```markdown …```, сохраняя внутреннюю разметку."""
    text = text.strip()
    opening, _, tail = text.partition("\n")
    wrapped = _OCR_FENCE.fullmatch(opening.rstrip())
    if wrapped and (layout or (wrapped[2] or "").lower() in ("markdown", "md")):
        body, _, closing = tail.rpartition("\n")
        if closing.strip() == wrapped[1]:
            return body.strip()
    return text


def visible_chars(markdown: str) -> int:
    text = html.unescape(_TAG.sub(" ", _MARKDOWN_IMAGE.sub(" ", markdown)))
    return alnum_count(text)


def extends_ocr(original: str, candidate: str) -> bool:
    """Дополнительный результат сохраняет все исходные строки дословно и в том же порядке."""
    count = visible_chars(original)
    if visible_chars(candidate) < count + max(20, count // 4):
        return False
    return preserves_lines(original, candidate)


def ocr_heading(text):
    if match := _OCR_HEADING.match(text):
        return match.start(1), match[1]


def repair_heading(text, start, crop):
    crop = re.sub(r"^#{1,6}[ \t]+", "", crop[:8000], flags=re.M)
    corrected = correct_heading(start[1], crop)
    return text if corrected is None else text[:start[0]] + corrected + text[start[0]+len(start[1]):]


def ocr_warning(text):
    return bool(garbled_chars(text) or (not _TAG.search(text) and suspect_words(text)))


def reconcile_ocr(pages, targets):
    plain = {n: text for n, text in pages.items() if not _TAG.search(text)}
    return reconcile(plain, list(set(targets) & plain.keys())) if len(plain) >= 3 else {}


PEOPLE = re.compile(r"(?i)(?:участники|присутствовали|ответственн\w*|исполнител\w*|сотрудник\w*|attendees|participants)\s*[:=]\s*([^\n\t]+)")
OBJECTS = re.compile(r"(?i)(?:объект\w*|проект\w*|площадк\w*|project|location)\s*[:=]\s*([^\n\t]+)")


def record_fields(text):
    return PEOPLE.findall(text), OBJECTS.findall(text)


def record_context(nearby, term):
    context = "\n".join(s[:500] for s in nearby)
    people = [person.strip() for group in PEOPLE.findall(context) for person in re.split("[,;]", group)
              if person.strip() and term not in person.casefold()]
    return {"text": context, "people": list(dict.fromkeys(people)),
           "objects": OBJECTS.findall(context), "meetings": [s[:300] for s in nearby if MEETING.search(s)]}


def namesakes(text, term):
    pattern = re.compile(r"(?i)\b" + re.escape(term) + r"(?:а|у|ым|ом|е|ой|ых|ыми)?\b"
                         r"(?:[ \t]+[а-яa-z]\.(?:[ \t]*[а-яa-z]\.)?)?")
    return sorted({m[0].strip() for m in pattern.finditer(text) if "." in m[0]})[:20]


def mask_columns(text):
    secrets = []

    def store(value):
        secrets.append(value)
        return f"⟦•••• {len(secrets)}⟧"

    columns = {}
    lines = []
    for line in text.splitlines():
        row = SHEET_ROW.match(line)
        if row:
            cells = row[3].split("\t")
            sheet = row[1]
            for i, cell in enumerate(cells):
                if cell.strip().casefold() in {"пароль", "password"}:
                    columns.setdefault(sheet, set()).add(i)
                elif cell and i in columns.get(sheet, ()):
                    cells[i] = store(cell)
            line = f"{sheet} [{row[2]}] " + "\t".join(cells)
        lines.append(line)
    text = "\n".join(lines)
    return text, secrets

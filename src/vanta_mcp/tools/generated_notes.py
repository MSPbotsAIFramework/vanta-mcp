"""Vanta specifics for the generated tools (hooks read by generated.py)."""
import json
import re
from typing import Any

from ..generated_client import MAX_UPLOAD_BYTES, file_part, is_file_value
from .generated_ops import OPS

UNTESTED = True

# Presigned / temporary links are bearer credentials for a file: only the tools below return them.
DROP_FIELDS = ("downloadUrl", "fileUrl", "companyLogo")
DROP_PATTERN = r"passw(or)?d(hash|digest)?$"
ACCEPTED_EMPTY = ("vanta_evaluate_document", "vanta_deactivate_test_entity", "vanta_reactivate_test_entity")
OVERWRITES = ("vanta_archive_risk_scenario", "vanta_snooze_framework", "vanta_replace_document_resource_file",
              "vanta_upload_trust_center_favicon", "vanta_upload_compliance_framework_badge")
PAGING_PARAMS = (("page_size", "page_cursor"),)

_LINK = "temporary pre-signed download links (bearer access to the file until they expire) in plain text"
SECRET_TOOLS = {
    "vanta_get_questionnaire_export": f"Returns {_LINK}: downloadUrl.",
    "vanta_get_framework_controls_export": f"Returns {_LINK}: downloadUrl.",
    "vanta_list_knowledge_base_resources": f"Returns {_LINK}: fileUrl of each document resource, plus the resource records (may include customer-facing and internal content).",
    "vanta_get_knowledge_base_resource": f"Returns {_LINK}: fileUrl, plus the resource record.",
    "vanta_list_audit_evidence_urls": f"Returns {_LINK}: the evidence file urls.",
    "vanta_list_information_request_auditor_files": f"Returns {_LINK}: the url of each auditor file.",
    "vanta_list_information_request_evidence": f"Returns {_LINK}: the url of each evidence file.",
    "vanta_get_information_request_evidence": f"Returns {_LINK}: the url of the evidence file.",
    "vanta_initiate_information_request_auditor_file_upload": "Returns a temporary upload URL and the form fields that authorise one file transfer, in plain text. This server cannot send the file to that URL, so use it only when the caller can.",
}

_FILE_OBJ = ('{"filename": "report.pdf", "content_base64": "<base64>", "content_type": "application/pdf"}'
             ' (or {"filename": "notes.csv", "text": "<plain text>"}); at most %d bytes after decoding' % MAX_UPLOAD_BYTES)

_SENT = re.compile(r"notif|invite|reminder|send", re.I)


def _files(op) -> list[str]:
    b = op.get("body") or {}
    return list(b.get("files") or [])


def body_desc(op) -> str | None:
    files = _files(op)
    if not files:
        return None
    base = op["body"]["desc"].rstrip()
    return f"{base}. Plain fields are strings (JSON values are sent as JSON text). {', '.join(files)} is a file object: {_FILE_OBJ}."


def reject(op, args: dict[str, Any]) -> str | None:
    """Refuse a malformed file before anything is sent."""
    files = _files(op)
    if not files:
        return None
    body = args.get("body")
    if not isinstance(body, dict):
        return "body must be an object of form fields"
    for name in files:
        v = body.get(name)
        if v is None:
            return f"body.{name} is required: a file object {_FILE_OBJ}"
        if not is_file_value(v):
            return f"body.{name} must be a file object {_FILE_OBJ}"
        try:
            file_part(v)
        except ValueError as exc:  # binascii.Error is a ValueError
            return f"body.{name}: {exc}"
    return None


_OVERRIDES = {
    "remove_people_from_group": "Removes the listed people from the group in Vanta; add them again with the add tool to undo.",
    "mark_as_people": "Marks the listed accounts as people (they then count in people compliance); undo with the mark-as-not-people tool.",
    "mark_as_not_people": "Marks the listed accounts as not people (they drop out of people compliance); undo with the mark-as-people tool.",
    "update_trust_center_viewer": "Changes the viewer's access settings on the Trust Center; the previous settings are not kept, so note them first.",
    "set_leave_for_person": "Records a leave period for the person in Vanta (replacing any existing one; the person becomes inactive); clear it with the clear-leave tool.",
    "clear_leave_for_person": "Removes the recorded leave period of the person in Vanta (the person becomes active again); set it again to restore.",
    "set_owner_for_control": "Replaces the owner of the control (a null userId removes the owner); the previous owner is not kept, so note it first.",
    "set_owner_for_document": "Replaces the owner of the document (a null userId removes the owner); the previous owner is not kept, so note it first.",
    "submit_risk_for_approval": "Submits the risk scenario for approval, which changes its approval status; withdraw it with the cancel-approval-request tool.",
    "set_status_for_vendor": "Changes the status of the vendor in Vanta; the previous status is not kept, so note it first.",
    "evaluate_document": "Requests an automated evaluation of the document; Vanta deduplicates repeated requests and answers 202 or 204 with no body. Read the result with the get-evaluation tool.",
    "create_deletion_request": "Submits a data deletion (right to be forgotten) request for a person; once processed the data is gone and cannot be restored.",
    "offboard_people": "Marks the people as offboarded and starts their offboarding tasks. Setting them active again is only possible in the Vanta app.",
    "deactivate_users": "Removes the users' access to Vanta. They can be re-invited in the Vanta app; this API has no reactivate call.",
    "import_idp_groups": "Creates Vanta groups from identity-provider groups and syncs their members; delete the groups to undo.",
    "import_reporting_managers": "Sets or clears the reporting manager of every person listed in the CSV (replaces the previous manager; the previous values are not kept).",
    "create_custom_agent": "Creates a custom agent that will run its prompt on its trigger without further action. Delete it in the Vanta app to stop it.",
    "approve_questionnaire": "Marks the questionnaire approved, which locks it for review; there is no API call to revert it.",
    "complete_questionnaire": "Marks the questionnaire completed.",
    "approve_trust_center_access_request": "Grants the requester access to the Trust Center's private documents and notifies them by email; revoke through the viewer tools.",
    "deny_trust_center_access_request": "Denies the access request and notifies the requester by email; the decision cannot be reverted through the API.",
    "add_trust_center_viewer": "Grants a person access to the Trust Center's private documents and emails an invitation; remove the viewer to revoke.",
    "send_notifications_to_all_subscribers": "Emails the update to every subscriber; sent emails cannot be recalled.",
    "send_trust_center_update_notifications": "Emails the update to the chosen subscribers; sent emails cannot be recalled.",
    "send_trust_center_viewer_invite_reminder": "Emails the viewer an invitation reminder; it cannot be recalled.",
    "invite_to_assessment": "Emails assessment invitations to the vendor contacts; sent emails cannot be recalled.",
    "share_information_request_list": "Shares the information request list with the customer, who is notified; it cannot be unshared through the API.",
    "accept_information_request_evidence": "Marks the evidence accepted for the auditor's request.",
    "flag_information_request_evidence": "Flags the evidence for the customer to fix.",
    "offboard": "Offboards the person.",
    "snooze_framework": "Snoozes the framework; undo with the reactivate-framework tool.",
    "reactivate_framework": "Reactivates a snoozed framework.",
    "deactivate_test_entity": "Excludes the entity from the test; undo with the reactivate-test-entity tool.",
    "reactivate_test_entity": "Includes the entity in the test again.",
    "deactivate_vulnerabilities": "Stops monitoring the vulnerabilities; undo with the reactivate-vulnerabilities tool.",
    "reactivate_vulnerabilities": "Resumes monitoring of the vulnerabilities.",
    "delete_control": "Deactivates the control (it leaves the active list). No API call restores it; it may be restorable in the Vanta app.",
    "archive_risk_scenario": "Archives the risk scenario; no API call unarchives it.",
    "delete_document": "Deletes the document and its uploaded files. It cannot be recovered through the API.",
    "delete_knowledge_base_resource": "Hard-deletes the resource; it cannot be recovered.",
    "update_company_profile": "Overwrites the fields sent in the organization's company profile; previous values are not kept.",
    "update_trust_center": "Changes the public Trust Center settings; the changes may be visible to visitors immediately.",
    "create_trust_center_resource": "Adds a document to the Trust Center; if isPublic is true it is visible to anyone. Delete the document to undo.",
    "upload_trust_center_favicon": "Replaces the Trust Center favicon; the previous file is not kept.",
    "upload_compliance_framework_badge": "Replaces the badge image of the framework on the Trust Center; the previous image is not kept.",
    "replace_document_resource_file": "Replaces the file of the document resource in place; the previous file is not kept.",
    "initiate_information_request_auditor_file_upload": "Opens an upload slot for one auditor file; nothing is attached until it is finalized with the finalize tool after the file has been sent to the returned URL.",
    "finalize_information_request_auditor_file_upload": "Attaches the uploaded file to the information request. Call it only after the file transfer to the URL from the initiate tool succeeded.",
}
_SYNC = re.compile(r"^put_")


def _effect(op) -> str:
    n = op["name"].removeprefix("vanta_")
    m = op["method"]
    if n in _OVERRIDES:
        return _OVERRIDES[n]
    if op["path"].startswith("/v1/resources/") and m == "PUT":
        return ("Replaces the full set of this resource type that the connected application reports to Vanta: items left out are treated as removed. "
                "Send the complete list every time; the previous set is not kept.")
    if _files(op) or "upload" in n:
        return "Adds the uploaded file to the record in Vanta; delete the file or record to undo, where a delete tool exists."
    if m == "DELETE":
        return "Deletes or unlinks data in Vanta. There is no undelete call in the API: it cannot be recovered through this tool, so recreate it by hand if needed."
    if m == "PUT":
        return "Replaces the stored data with what is sent (full overwrite): anything left out may be cleared and the old values are not kept. Read the current values first."
    if m == "PATCH":
        return "Changes the fields sent on the existing record; the previous values are not kept, so note them before changing."
    if re.match(r"(create|add|start|duplicate)_", n):
        return "Creates new data in Vanta; delete the new record to undo it, where a delete tool exists."
    return "Changes data in Vanta by triggering this action; it may not be reversible through the API."


_SENSITIVE = (
    ("/v1/people", "names, work emails, employment and leave status, group and security-training details of staff"),
    ("/v1/users", "names, work emails, roles and access details of Vanta users"),
    ("/v1/groups", "group names and the staff in them"),
    ("/v1/monitored-computers", "device names, serial numbers, operating systems, owners and security-check results"),
    ("/v1/contracts", "customer contract records (accounts, dates, status)"),
    ("/v1/customer-trust", "customer accounts, contact emails, questionnaire answers and tags"),
    ("/v1/trust-centers", "viewer and subscriber emails, access requests and chatbot conversations"),
    ("/v1/knowledge-base", "internal security answers and document resources"),
    ("/v1/event-logs", "audit-log events with actor emails and actions"),
    ("/v1/integrations", "connected integrations and their discovered resources (names, ids, configuration metadata)"),
    ("/v1/vulnerab", "vulnerable assets, packages and remediation records"),
    ("/v1/vendor", "vendor alerts and security-incident findings"),
    ("/v1/discovered-vendors", "vendors and the accounts that use them"),
    ("/v1/documents", "document links and uploaded file records"),
    ("/v1/audits", "audit evidence, auditor and staff details, comments and risk records"),
    ("/v1/experimental", "personal data in data subject requests"),
    ("/v1/resources", "resource inventory records the connected application reported to Vanta"),
    ("/v1/personnel", "notification settings for staff"),
)


def _sensitive(op) -> str:
    for prefix, what in _SENSITIVE:
        if op["path"].startswith(prefix):
            return f"Sensitive content: returns {what}."
    return "Sensitive content: returns personal, account or security-related details."


EFFECTS = {o["name"]: _effect(o) for o in OPS if o["cls"] in ("write", "high_risk")}
EFFECTS.update({o["name"]: _sensitive(o) for o in OPS if o["cls"] == "restricted_read" and o["name"] not in SECRET_TOOLS})


def _trim(o):
    if isinstance(o, dict):
        return {k: v for k, v in ((k, _trim(v)) for k, v in o.items()) if v not in (None, "", {}, [])}
    if isinstance(o, list):
        return [_trim(v) for v in o]
    return o


def shape(op, kw, data):
    """Files come back whole, links of the secret tools are never cut, and a cut list says how to get the rest."""
    from . import generated as G

    if isinstance(data, dict) and set(data) == {"_file"}:
        return json.dumps(data["_file"], ensure_ascii=False)
    if isinstance(data, dict) and set(data) == {"_empty"}:
        if (op.get("empty_ok") and data["_empty"] == 204) or (data["_empty"] == 202 and op["name"] in ACCEPTED_EMPTY):
            return json.dumps({"ok": True})
        return G.error_envelope("upstream_error", "Vanta answered HTTP %s without the record it normally returns. %s" % (data["_empty"], G.UNKNOWN), False)
    if op["name"] in SECRET_TOOLS:
        return json.dumps(_trim(data), ensure_ascii=False)  # links are returned whole, never cut
    res = data.get("results") if isinstance(data, dict) else None
    if not (isinstance(res, dict) and isinstance(res.get("data"), list)):
        return None
    items, n = res["data"], len(res["data"])
    params = frozenset(p["py"] for p in op["params"])
    if "page_size" not in params or "page_cursor" not in params:  # no paging parameters: nothing to continue with
        k = min(n, G.MAX_ITEMS)
        if k >= n:
            return None
        trial = {**data, "results": {**res, "data": items[:k], "_truncated": f"Showing the first {k} of {n} items; this tool has no paging parameter, so narrow the query."}}
        return G.render(trial, params)
    k = min(n, G.MAX_ITEMS)
    while True:
        trial = {**data, "results": {**res, "data": items[:k]}}
        if k < n:
            trial["results"]["pageInfo"] = {"hasNextPage": True}
            trial["results"]["_truncated"] = (f"Showing the first {k} of {n} items; the page cursor is withheld because it points past the "
                                              f"omitted ones. Repeat the same call (same page_cursor as before) with page_size={k} (or less), then pass pageInfo.endCursor as page_cursor for the next page.")
        text = G.render(trial, params)
        if '"partial"' not in text[:40] or k <= 1:
            return text
        k = max(1, k // 2)

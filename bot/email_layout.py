"""Self-contained, table-based HTML for mail clients without external assets."""

from html import escape

from .notifications import LABELS

# Status is also written in full, so the color is never the only cue.
COLORS = {
    "created": ("#204e9b", "#eaf1ff"),
    "assignment": ("#204e9b", "#eaf1ff"),
    "reminder": ("#214e98", "#eaf1ff"),
    "pending": ("#9d341d", "#fff0e9"),
    "submitted": ("#4c4399", "#f0eeff"),
    "review": ("#86530d", "#fff4dc"),
    "done": ("#056349", "#dff6ed"),
    "returned": ("#9d341d", "#fff0e9"),
    "skipped": ("#495572", "#edf0f5"),
}


def render(data):
    event = data.get("event", "reminder")
    color, tint = COLORS[event]
    title = escape(data["title"])
    reference = (
        f"Task #{int(data['task_id'])}" if "task_id" in data else escape(data["date"])
    )
    lead = escape(data.get("lead", data["text"])).replace("\n", "<br>")
    rows = []
    for label, value in data.get("fields", []):
        rows.append(f"""
        <tr>
          <th class="field" style="width:32%;padding:13px 12px 13px 0;text-align:left;vertical-align:top;font-size:14px;line-height:21px;font-weight:400;color:#52647c;border-top:1px solid #e2e8ef" scope="row">{escape(label)}</th>
          <td class="value" style="padding:13px 0;text-align:left;vertical-align:top;font-size:15px;line-height:21px;font-weight:600;color:#132c44;border-top:1px solid #e2e8ef;overflow-wrap:anywhere;word-break:break-word">{escape(value)}</td>
        </tr>""")
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<title>{LABELS[event]} · {title}</title>
<style>
@media screen and (max-width:520px) {{
  .outer {{padding:12px 6px!important}}
  .inset {{padding-left:20px!important;padding-right:20px!important}}
  .field,.value {{display:block!important;width:100%!important}}
  .field {{padding:12px 0 2px!important;font-size:13px!important}}
  .value {{padding:0 0 12px!important;border:0!important}}
  h1 {{font-size:25px!important;line-height:31px!important}}
}}
</style></head>
<body style="margin:0;background:#eff3f7;color:#132c44;font-family:Arial,Helvetica,sans-serif">
<div style="display:none;max-height:0;overflow:hidden;opacity:0">{lead}</div>
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" bgcolor="#eff3f7"><tr>
<td align="center" class="outer" style="padding:36px 14px">
<!--[if mso]><table role="presentation" width="600" cellspacing="0" cellpadding="0"><tr><td><![endif]-->
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" bgcolor="#ffffff" style="max-width:600px;border:1px solid #dbe3eb;border-radius:14px;overflow:hidden;table-layout:fixed">
<tr><td bgcolor="#102b43" class="inset" style="padding:22px 36px;border-radius:13px 13px 0 0">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr>
    <td width="32" height="32" align="center" bgcolor="#83e1c2" style="border-radius:9px;font-size:21px;font-weight:bold;color:#102b43">&#10003;</td>
    <td style="padding-left:11px;font-size:18px;color:#ffffff;font-weight:bold">Group Tasks</td>
    <td align="right" style="font-size:13px;color:#c5d7e8">{reference}</td>
  </tr></table>
</td></tr>
<tr><td class="inset" style="padding:32px 36px 24px;text-align:left;overflow-wrap:anywhere;word-break:break-word">
  <span style="display:inline-block;background:{tint};color:{color};border-radius:6px;padding:7px 11px;font-size:11px;font-weight:bold;letter-spacing:1px">{LABELS[event].upper()}</span>
  <h1 style="margin:16px 0 10px;font-size:30px;line-height:37px;color:#102b43;letter-spacing:-.6px">{title}</h1>
  <p style="margin:0;font-size:16px;line-height:25px;color:#40546a">{lead}</p>
</td></tr>
<tr><td class="inset" style="padding:0 36px 24px">
  <table width="100%" cellpadding="0" cellspacing="0" aria-label="Task details" style="table-layout:fixed;border-collapse:collapse">{"".join(rows)}</table>
</td></tr>
<tr><td class="inset" bgcolor="#f8fafc" style="padding:18px 36px;border-top:1px solid #e2e8ef;font-size:12px;line-height:19px;color:#52647c;text-align:left;border-radius:0 0 13px 13px">
  Automated group notification &nbsp;·&nbsp; {reference}<br>
  Replies do not update the task. All recipients are visible in the To field.
</td></tr></table>
<!--[if mso]></td></tr></table><![endif]-->
</td></tr></table></body></html>"""

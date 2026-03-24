"""Quick regression test for solid_locator_generator against steps_stage1.json patterns."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from app.generators.solid_locator_generator import generate_solid_locator_explained as g

def step(html, css, action="click"):
    return {'action': action, 'element': {'html': html, 'selector': {'css': css}}}

cases = [
    # (description, step, expected_substring)
    ("Step1 JET pipe id",
     step('<input id="idcs-signin-basic-signin-form-username|input" type="text">', "", "fill"),
     "//input[@id='idcs-signin-basic-signin-form-username|input']"),

    ("Step4 button text",
     step('<button class="oj-button-button"><!--ko-->Next<!--/ko--></button>', ""),
     "//button[normalize-space"),

    ("Step5 SVG ADF id",
     step('<svg id="pt1:_UIShome::icon" aria-label="Home"></svg>', ""),
     "local-name()='svg'"),

    ("Step7 title+inner-text",
     step('<div id="pt1:_UISnvr:0:nvgpgl2_groupNode_payables" title="Payables">'
          '<div><span class="x3a0">Payables</span></div></div>', ""),
     "@title='Payables' and .//span"),

    ("Step9 img alt",
     step('<img id="_FOpt1:icon" title="Tasks" alt="Tasks">', ""),
     "//img[@alt='Tasks']"),

    ("Step13 role=option + data-afr-label",
     step('<li role="option" id="_FOpt1:su0" data-afr-label="FU01 US BU01" class="AFAutoSuggestItem">FU01 US BU01</li>', ""),
     "@role='option' and @data-afr-label='FU01 US BU01'"),

    ("Step28 role=button + aria-label",
     step('<a role="button" aria-label="Expand Lines" href="#" id="_FOpt1:foo" title="Expand Lines"></a>', ""),
     "@role='button' and @aria-label='Expand Lines'"),

    ("Step38 text outer tag",
     step('<a href="#" class="xrg" role="button"><span class="xrk">Save</span></a>', ""),
     "//a[normalize-space"),

    ("Step41 nested span text",
     step('<a href="#" class="xrg" role="button"><span class="xrk"><span class="x1k8">S</span>ave and Close</span></a>', ""),
     "//a[normalize-space"),

    ("Step42 img alt long",
     step('<img id="_FOpt1:_UIScmil2u" title="Settings and Actions" alt="Settings and Actions">', ""),
     "//img[@alt='Settings and Actions']"),

    ("ADF colon id",
     step('<a id="_FOpt1:_FOr1:0:_FONSr2:0:_FOTRaT:0:RAtl1" href="#">Create Invoice</a>', ""),
     '@id="_FOpt1:_FOr1:0:_FONSr2:0:_FOTRaT:0:RAtl1"'),

    ("Clean id",
     step('<button id="submitBtn" type="button">Go</button>', ""),
     "#submitBtn"),
]

all_pass = True
for desc, st, expected in cases:
    loc, rule = g(st)
    ok = expected in loc
    status = "PASS" if ok else "FAIL"
    if not ok:
        all_pass = False
    print(f"[{status}] {desc}")
    if not ok:
        print(f"       expected: ...{expected}...")
        print(f"       got:      {loc}  (rule={rule})")

print()
print("ALL PASS" if all_pass else "SOME FAILED")
sys.exit(0 if all_pass else 1)

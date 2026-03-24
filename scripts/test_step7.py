from app.generators.solid_locator_generator import generate_solid_locator_explained as g

# Exact outerHTML from steps_stage1.json Step 7
html = ('<div id="pt1:_UISnvr:0:nvgpgl2_groupNode_payables" title="Payables" '
        'class="p_AFHoverTarget navmenu-header x1a">'
        '<div><span class="x3a0">Payables</span></div>'
        '<div><a id="pt1:_UISnvr:0:nvgcil_groupNode_payables" title="Expand Payables" '
        'class="svg-func svg-highlight size12 xko" onclick="this.focus();return false;" href="#">'
        '<svg></svg><span class="xmv"> </span></a></div></div>')

step = {'action': 'click', 'element': {'html': html, 'selector': {'css': ''}}}
loc, rule = g(step)
expected = "//div[@title='Payables' and .//span[normalize-space(.)='Payables']]"

print(f"Generated: {loc}")
print(f"Expected:  {expected}")
print(f"Rule:      {rule}")
print(f"Match:     {loc == expected}")

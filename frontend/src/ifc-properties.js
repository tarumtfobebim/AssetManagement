import { formatOptional } from './mapping-presentation.js';

const dimension = value => typeof value === 'string' && /^\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)\s*[^\d\s].*$/u.test(value) ? value : null;
export function ifcPropertyGroups(element) {
  if (!element) return [];
  const p = element.properties || {};
  const groups = [
    ['Identification', [['Type name', element.typeName], ['IFC classification', element.ifcClassification]]],
    ['Spatial information', [['Model', element.identity?.modelKey], ['Storey', element.storey]]],
    ['Product information', [['Reference', p.Reference], ['Manufacturer', p.Manufacturer], ['Model number', p['Model number']], ['Serial number', p['Serial number']]]],
    ['Material information', [['Material', p.Material]]],
    ['Dimensions', ['Width', 'Height', 'Length', 'Depth'].map(key => [key, dimension(p[key])])],
    ['Building component information', [['Is external', p['Is external']], ['Load bearing', p['Load bearing']], ['Fire rating', p['Fire rating']]]],
  ];
  return groups.map(([title, fields]) => [title, fields.map(([label, value]) => [label, formatOptional(value)]).filter(([, value]) => value !== '')]).filter(([, fields]) => fields.length);
}
export function renderIfcProperties(element, title, current = null, summaryLabel = 'Additional IFC information') {
  const groups = ifcPropertyGroups(element), liveGroups = ifcPropertyGroups(current); if (!groups.length && !liveGroups.length) return null;
  const root = document.createElement('details'); root.className = 'ifc-property-groups';
  const summary = document.createElement('summary'); summary.textContent = summaryLabel; root.append(summary);
  function appendGroups(groups, source) {
  if (source) { const sourceHeading = document.createElement('h4'); sourceHeading.className = 'property-source-heading'; sourceHeading.textContent = source; root.append(sourceHeading); }
  for (const [name, fields] of groups) {
    const section = document.createElement('section'); section.className = 'property-category'; const label = document.createElement('h4'); label.textContent = name; section.append(label);
    const list = document.createElement('dl');
    for (const [field, value] of fields) { const row = document.createElement('div'); row.className = /name|reference|material|model/i.test(field) ? 'property-wide' : ''; const term = document.createElement('dt'); term.textContent = field; const data = document.createElement('dd'); data.textContent = value; row.append(term, data); list.append(row); }
    section.append(list); root.append(section);
  }
  }
  appendGroups(groups, current ? title : null);
  if (liveGroups.length) appendGroups(liveGroups, 'Current IFC information (not verified)');
  return root;
}

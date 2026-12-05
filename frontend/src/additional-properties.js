export function additionalValue(value, exists = true) {
  if (!exists) return 'Not available';
  if (value === null) return 'Not provided';
  if (Array.isArray(value)) return value.length ? value.map(item => typeof item === 'object' ? (item.name ?? item.id ?? 'Not available') : String(item)).join(', ') : 'None';
  if (value === '') return 'Not provided';
  if (value === false) return 'No';
  if (value === true) return 'Yes';
  return String(value);
}

export function additionalGroups(asset) {
  const p = asset?.additional_properties;
  if (!p) return [];
  const val = key => additionalValue(p[key], Object.hasOwn(p, key));
  const related = key => p[key] == null ? val(key) : additionalValue(p[key].name ?? p[key].id, true);
  const lastSeen = p.last_seen?.timestamp;
  const lastSeenDate = lastSeen ? new Date(lastSeen) : null;
  return [
    ['Asset identification', [['Tags', val('tags')]]],
    ['Asset relationships', [['Parent asset', related('parent')], ['Child assets', val('children')]]],
    ['Assignment and classification', [['Assigned', p.assignee == null ? val('assignee') : additionalValue(p.assignee.assigned)], ['Template', related('template')]]],
    ['Additional tracking and maintenance information', [['Last seen', p.last_seen == null ? val('last_seen') : lastSeenDate && !Number.isNaN(lastSeenDate.getTime()) ? lastSeenDate.toLocaleString() : additionalValue(lastSeen, Object.hasOwn(p.last_seen, 'timestamp'))], ['Issues', val('issues')], ['Reminders', val('reminders')]]],
  ];
}

export function renderAdditionalProperties(asset, creation = asset) {
  const root = document.createElement('details'); root.className = 'additional-properties';
  const summary = document.createElement('summary'); summary.textContent = 'Additional asset information'; root.append(summary);
  const note = document.createElement('p'); note.textContent = 'Latest synchronized ItemIT information. Changes do not require mapping verification.'; root.append(note);
  if (!asset?.additional_properties || asset.additional_properties_status !== 'SUCCESS') { const status = document.createElement('p'); status.textContent = asset?.additional_properties_status === 'FAILED' ? 'The last retrieval failed; previously retrieved information may be outdated.' : asset?.additional_properties ? 'Retrieval status unavailable.' : 'Not yet retrieved.'; root.append(status); }
  if (asset?.additional_properties_retrieved_at) { const date = new Date(asset.additional_properties_retrieved_at); if (!Number.isNaN(date.getTime())) { const timestamp = document.createElement('p'); timestamp.textContent = `Last retrieved: ${date.toLocaleString()}`; root.append(timestamp); } }
  const createdAt = creation?.createdAt || creation?.created?.at?.timestamp;
  const createdBy = creation?.created?.by?.name;
  if (createdAt || createdBy) { const section = document.createElement('section'); section.className = 'property-category'; const heading = document.createElement('h4'); heading.textContent = creation === asset ? 'Creation information' : 'Last-verified creation information'; section.append(heading); const list = document.createElement('dl'); for (const [label, value] of [['Created', createdAt && !Number.isNaN(new Date(createdAt).getTime()) ? new Date(createdAt).toLocaleString() : createdAt], ['Created by', createdBy]]) { if (!value) continue; const row = document.createElement('div'); row.className = 'property-wide'; const term = document.createElement('dt'); term.textContent = label; const data = document.createElement('dd'); data.textContent = value; row.append(term, data); list.append(row); } section.append(list); root.append(section); }
  for (const [title, fields] of additionalGroups(asset)) {
    const section = document.createElement('section'); section.className = 'property-category'; const heading = document.createElement('h4'); heading.textContent = title; section.append(heading);
    const list = document.createElement('dl'); for (const [label, value] of fields) { const row = document.createElement('div'); row.className = /parent|child|tags|template/i.test(label) ? 'property-wide' : ''; const term = document.createElement('dt'); term.textContent = label; const data = document.createElement('dd'); data.textContent = value; row.append(term, data); list.append(row); } section.append(list); root.append(section);
  }
  return root;
}

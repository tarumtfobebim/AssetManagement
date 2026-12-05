function present(value) { return typeof value === 'string' && value.trim() ? value : ''; }

// Format known user-facing values without exposing raw JSON or losing false/0.
export function formatOptional(value) {
  if (value === null || value === undefined) return '';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (typeof value === 'string') return value.trim() ? value : '';
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : '';
  if (Array.isArray(value)) return value.map(formatOptional).filter(Boolean).join(', ');
  if (typeof value === 'object') {
    if ('name' in value) return formatOptional(value.name);
    return Object.entries(value).map(([key, item]) => { const text = formatOptional(item); return text ? `${key}: ${text}` : ''; }).filter(Boolean).join(', ');
  }
  return '';
}

export function optionalDetails(details) {
  return details.map(detail => ({ ...detail, value: formatOptional(detail.value) })).filter(detail => detail.value !== '');
}

export function fullIfcDisplayName(mapping, indexedElement) {
  return mapping?.ifc_verified_available ? present(mapping.ifc_name) : mapping && Object.hasOwn(mapping, 'ifc_verified_available') ? '' : present(mapping?.ifc_name) || present(indexedElement?.name) || '';
}

export function mappingDisplayName(mapping, asset, indexedElement) {
  const stored = present(mapping?.display_name);
  if (stored) return stored;
  const assetName = present(asset?.name) || present(mapping?.itemit_name);
  const ifcName = fullIfcDisplayName(mapping, indexedElement);
  if (ifcName && assetName) return ifcName.length <= assetName.length ? ifcName : assetName;
  return ifcName || assetName || 'Unnamed mapped asset';
}

// New mapping responses contain a minimal verified projection; legacy servers
// without this projection cannot safely supply verified presentation values.
export function verifiedIfcElement(mapping, indexedElement) {
  if (!mapping) return indexedElement;
  if (!mapping.ifc_verified_available) return { identity: indexedElement?.identity || { modelKey: mapping.model_key, globalId: mapping.ifc_global_id }, name: '', ifcType: '', description: null, objectType: null, tag: null };
  return { identity: indexedElement?.identity || { modelKey: mapping.model_key, globalId: mapping.ifc_global_id }, name: mapping.ifc_name, ifcType: mapping.ifc_type, description: mapping.ifc_description, objectType: mapping.ifc_object_type, tag: mapping.ifc_tag, typeName: mapping.ifc_type_name, storey: mapping.ifc_storey, ifcClassification: mapping.ifc_source_classification, properties: mapping.ifc_display_properties, candidate: { classification: mapping.ifc_classification } };
}
export function verifiedItemitAsset(mapping) {
  if (!mapping || !mapping.itemit_verified_available) return null;
  return { id: mapping.itemit_item_id, name: mapping.itemit_name, serial: mapping.itemit_serial, current_location: mapping.itemit_current_location, description: mapping.itemit_description, type: mapping.itemit_type, collections: mapping.itemit_collections, archived: mapping.itemit_archived, createdAt: mapping.itemit_created_at, created: { by: { name: mapping.itemit_created_by_name } } };
}

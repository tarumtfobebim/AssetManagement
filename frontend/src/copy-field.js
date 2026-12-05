import './copy-field.css';

// Enhance an existing identifier and button without changing the source value.
export function attachCopyField(button, value, label, valueNode = button.previousElementSibling) {
  if (!button || !valueNode || value == null) return;
  const field = document.createElement('span'); field.className = 'copy-field';
  valueNode.before(field); field.append(valueNode, button);
  const feedback = document.createElement('span'); feedback.className = 'copy-field-feedback'; feedback.setAttribute('role', 'status'); feedback.setAttribute('aria-live', 'polite'); field.append(feedback);
  button.type = 'button'; button.classList.add('copy-field-button'); button.textContent = '⧉';
  const normal = `Copy ${label}`;
  button.setAttribute('aria-label', normal); button.title = normal;
  let timer;
  button.addEventListener('click', async () => {
    clearTimeout(timer);
    try {
      await navigator.clipboard.writeText(String(value));
      button.textContent = '✓'; button.title = 'Copied'; button.setAttribute('aria-label', `${label} copied`); feedback.textContent = `${label} copied`;
    } catch {
      button.title = 'Copy unavailable'; button.setAttribute('aria-label', `Unable to copy ${label}`); feedback.textContent = `Unable to copy ${label}`;
    }
    timer = setTimeout(() => { button.textContent = '⧉'; button.title = normal; button.setAttribute('aria-label', normal); feedback.textContent = ''; }, 2000);
  });
}

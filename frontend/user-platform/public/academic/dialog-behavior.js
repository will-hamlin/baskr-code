export function enableLightDismiss(dialog) {
  let pressedOutside = false;
  const outside = event => {
    const rect = dialog.getBoundingClientRect();
    return event.clientX < rect.left || event.clientX > rect.right ||
      event.clientY < rect.top || event.clientY > rect.bottom;
  };
  dialog.addEventListener('pointerdown', event => {
    pressedOutside = event.target === dialog && outside(event);
  });
  dialog.addEventListener('click', event => {
    if (dialog.open && pressedOutside && event.target === dialog && outside(event)) dialog.close();
    pressedOutside = false;
  });
}

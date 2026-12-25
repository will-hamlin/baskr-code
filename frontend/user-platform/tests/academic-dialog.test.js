import { afterEach, expect, it, vi } from 'vitest';
import { enableLightDismiss } from '../public/academic/dialog-behavior.js';

afterEach(() => { document.body.innerHTML = ''; });
function setup() {
  const dialog = document.createElement('dialog');
  document.body.append(dialog);
  dialog.open = true;
  dialog.close = vi.fn(() => { dialog.open = false; });
  dialog.getBoundingClientRect = () => ({left:100,right:400,top:100,bottom:400});
  enableLightDismiss(dialog);
  return dialog;
}
function send(dialog, type, x, y) {
  dialog.dispatchEvent(new MouseEvent(type,{bubbles:true,clientX:x,clientY:y}));
}
it('closes on a backdrop press and click', () => {
  const dialog = setup();
  send(dialog,'pointerdown',50,200); send(dialog,'click',50,200);
  expect(dialog.close).toHaveBeenCalledOnce();
});
it('keeps the dialog open for clicks within its bounds', () => {
  const dialog = setup();
  send(dialog,'pointerdown',200,200); send(dialog,'click',200,200);
  expect(dialog.open).toBe(true);
});
it('does not close when a drag starts inside and ends outside', () => {
  const dialog = setup();
  send(dialog,'pointerdown',200,200); send(dialog,'click',50,200);
  expect(dialog.open).toBe(true);
});

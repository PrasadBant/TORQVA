// How each pin signal class is drawn in the 2D pin views and named in the 3D view's legend. Kept out of PinMapping.jsx so the lazy 3D chunk can use it without
// importing the page that loads it.
// Every class has a colour AND a line style AND a text tag, so none depends on colour alone.
export const CLASS_STYLE = {
  i2c: { tag: 'I²C', color: 'var(--hw-c1, #2f7bd1)', dash: '', width: 2 },
  spi: { tag: 'SPI', color: 'var(--hw-c2, #b0661b)', dash: '7 4', width: 2 },
  i2s: { tag: 'I²S', color: 'var(--hw-c3, #7a52c7)', dash: '2 3', width: 2.4 },
  onewire: { tag: '1-Wire', color: 'var(--hw-c4, #1f8f6b)', dash: '10 3 2 3', width: 2 },
  pwm: { tag: 'PWM / enable', color: 'var(--hw-c5, #c2412d)', dash: '', width: 3.6 },
  pulse: { tag: 'Pulse in', color: 'var(--hw-c6, #8a7a14)', dash: '1 4', width: 3 },
  gpio_out: { tag: 'Indicator out', color: 'var(--hw-c7, #5b6877)', dash: '5 2', width: 1.4 },
};

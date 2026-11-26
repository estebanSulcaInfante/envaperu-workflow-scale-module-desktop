import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import StationScaleDisplay from './StationScaleDisplay';

it('sigue las lecturas de E1 aunque el peso todavía no se pueda capturar', () => {
  const status = { modo: 'accura', base: 'KG', nombre: 'Balanza de producción', conectada: true, disponible: false };
  const { rerender } = render(<StationScaleDisplay status={{ ...status, kg_en_vivo: '0.000', estable: true }} />);
  expect(screen.getByText('0,0')).toBeTruthy();

  rerender(<StationScaleDisplay status={{ ...status, kg_en_vivo: '3.200', estable: false }} />);
  expect(screen.getByText('3,2')).toBeTruthy();
  expect(screen.getByText(/Estabilizando/)).toBeTruthy();

  rerender(<StationScaleDisplay status={{ ...status, conectada: false, kg_en_vivo: '3.200' }} />);
  expect(screen.getByText('—')).toBeTruthy();
});

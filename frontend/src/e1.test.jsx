import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { E1Inventory } from './e1';

describe('E1 Inventario de mesa', () => {
  beforeEach(() => {
    globalThis.fetch = vi.fn(async (url) => {
      if (String(url).endsWith('/api/mesa/balanza')) {
        return { ok: true, json: async () => ({ modo: 'accura', nombre: 'Balanza de producción · PESAJE-PLANTA-01', disponible: false, base: 'KG', estable: false, mensaje: 'Esperando lectura fresca.' }) };
      }
      return { ok: true, json: async () => ({ zonas: [], articulos: [], mangas: [], sesiones: [], pendientes: [], movimientos: [] }) };
    });
  });

  it('shows the real production balance and no Returns navigation', () => {
    render(<E1Inventory />);
    expect(screen.getByRole('heading', { name: 'Balanza de producción · PESAJE-PLANTA-01' })).toBeTruthy();
    expect(screen.queryByText(/Retornos/i)).toBeNull();
  });
});

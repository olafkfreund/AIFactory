/** @vitest-environment jsdom */
import { expect, it } from 'vitest';
import '@testing-library/jest-dom/vitest';
import { render, screen } from '@testing-library/react';
import { StatusBadgeButton } from './StatusBadgeButton';

it('names the icon-only badge button after its label', () => {
  render(<StatusBadgeButton iconOnly icon={<svg />} label="Claude Code" dotColor="bg-success" />);
  expect(screen.getByRole('button', { name: 'Claude Code' })).toBeInTheDocument();
});

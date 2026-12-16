import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { ImpactEmptyState } from './ImpactEmptyState';

describe('ImpactEmptyState', () => {
	it('renders the prompt and calls the add handler', async () => {
		const user = userEvent.setup();
		const onAddImpact = vi.fn();

		render(<ImpactEmptyState onAddImpact={onAddImpact} />);

		await user.click(screen.getByRole('button', { name: 'ADD IMPACT' }));

		expect(screen.getByText('Where has this film made an impact?')).toBeVisible();
		expect(onAddImpact).toHaveBeenCalledTimes(1);
	});

	it('names the five kinds of impact the ADD IMPACT form offers', () => {
		render(<ImpactEmptyState onAddImpact={vi.fn()} />);

		expect(
			screen.getByText(
				'Share recognition, screenings, teaching or research, references in other works, or articles and reviews so the community can see how this film travels.'
			)
		).toBeVisible();
	});

	it('can hide the add action', () => {
		render(<ImpactEmptyState canAdd={false} />);

		expect(screen.queryByRole('button', { name: 'ADD IMPACT' })).not.toBeInTheDocument();
	});
});

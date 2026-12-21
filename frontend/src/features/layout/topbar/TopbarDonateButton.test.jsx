import React from 'react';
import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { TopbarDonateButton } from './TopbarDonateButton';

describe('TopbarDonateButton', () => {
	it('opens the Cinemata donation site in a new tab without hiding the referrer', () => {
		render(<TopbarDonateButton />);

		const link = screen.getByRole('link', { name: 'DONATE' });
		expect(link).toHaveAttribute('href', 'https://support.cinemata.org');
		expect(link).toHaveAttribute('target', '_blank');
		expect(link).toHaveAttribute('rel', 'noopener');
	});

	it('names the click so the tracker counts it as donate_click', () => {
		render(<TopbarDonateButton />);

		expect(screen.getByRole('link', { name: 'DONATE' })).toHaveAttribute('data-analytics-action', 'donate_click');
	});

	it('shows the hand-heart icon unless the compact mobile layout hides it', () => {
		const { rerender } = render(<TopbarDonateButton />);
		expect(screen.getByRole('link', { name: 'DONATE' }).querySelector('svg')).not.toBeNull();

		rerender(<TopbarDonateButton showIcon={false} />);
		expect(screen.getByRole('link', { name: 'DONATE' }).querySelector('svg')).toBeNull();
	});
});

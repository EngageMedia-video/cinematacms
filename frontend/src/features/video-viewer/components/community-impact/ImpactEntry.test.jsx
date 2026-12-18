import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ImpactEntry } from './ImpactEntry';

function entry(overrides) {
	return {
		uid: 'e1',
		category: 'screening',
		title: 'Film Festival',
		status: 'approved',
		year: 2026,
		...overrides,
	};
}

describe('ImpactEntry "Added by"', () => {
	it("links the contributor's name to their profile", () => {
		render(<ImpactEntry entry={entry({ author_name: 'Dewi Lestari', author_username: 'dewi_l' })} />);

		const link = screen.getByRole('link', { name: 'Dewi Lestari' });
		expect(link.getAttribute('href')).toBe('/user/dewi_l/');
	});

	it('encodes the username in the profile URL', () => {
		render(<ImpactEntry entry={entry({ author_name: 'Odd Name', author_username: 'a b/c' })} />);

		expect(screen.getByRole('link', { name: 'Odd Name' }).getAttribute('href')).toBe('/user/a%20b%2Fc/');
	});

	it('shows the name without a link when the username is missing', () => {
		render(<ImpactEntry entry={entry({ author_name: 'Former Member', author_username: '' })} />);

		expect(screen.getByText('Former Member')).toBeTruthy();
		expect(screen.queryByRole('link', { name: 'Former Member' })).toBeNull();
	});
});

import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { ImpactPlaylistItem } from './ImpactGroup';

function playlist(overrides) {
	return {
		friendly_token: 'p1',
		title: 'Tech Tales Retrospective',
		url: '/playlists/p1',
		add_date: '2026-10-20T05:36:14+00:00',
		...overrides,
	};
}

describe('ImpactPlaylistItem "By"', () => {
	it("links the curator's name to their profile", () => {
		render(
			<ImpactPlaylistItem playlist={playlist({ curator_name: 'Nongnong', curator_url: '/user/christtan12/' })} />
		);

		expect(screen.getByRole('link', { name: 'Nongnong' }).getAttribute('href')).toBe('/user/christtan12/');
	});

	it('shows the name without a link when the profile URL is missing', () => {
		render(<ImpactPlaylistItem playlist={playlist({ curator_name: 'Nongnong' })} />);

		expect(screen.getByText('Nongnong')).toBeTruthy();
		expect(screen.queryByRole('link', { name: 'Nongnong' })).toBeNull();
	});
});

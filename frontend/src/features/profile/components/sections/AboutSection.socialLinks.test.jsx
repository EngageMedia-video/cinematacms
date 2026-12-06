import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';
import profileQueryClient, { PROFILE_QUERY_KEYS } from '../../queryClient';
import { AboutSection } from './AboutSection';

const AUTHOR = {
	username: 'rivers',
	name: 'Rivers Collective',
	description: '',
	location_info: [],
	social_media_links: '',
	social_links: [],
};

const INSTAGRAM = {
	url: 'https://www.instagram.com/rivers.collective/',
	platform: 'instagram',
	platform_name: 'Instagram',
	handle: 'rivers.collective',
};

function renderAbout(author) {
	return render(
		<QueryClientProvider client={profileQueryClient}>
			<AboutSection author={{ ...AUTHOR, ...author }} />
		</QueryClientProvider>
	);
}

describe('AboutSection links', () => {
	beforeEach(() => {
		profileQueryClient.clear();
		profileQueryClient.setQueryData(PROFILE_QUERY_KEYS.playlists(AUTHOR.username), { results: [] });
		profileQueryClient.setQueryData(PROFILE_QUERY_KEYS.similar(AUTHOR.username, ''), { results: [] });
	});

	it('shows a platform link as the @handle with the platform icon', () => {
		renderAbout({ social_links: [INSTAGRAM] });

		const link = screen.getByRole('link', { name: 'rivers.collective on Instagram, opens in a new tab' });
		expect(link).toHaveAttribute('href', 'https://www.instagram.com/rivers.collective/');
		expect(link).toHaveAttribute('title', 'Instagram: @rivers.collective');
		expect(link).toHaveTextContent('@rivers.collective');
		expect(link.querySelector('[data-icon="socialInstagram"]')).not.toBeNull();
	});

	it('shows any other link as its full address', () => {
		renderAbout({
			social_links: [
				{
					url: 'https://www.festival.example.org/programme/?year=2026',
					platform: null,
					platform_name: null,
					handle: null,
				},
			],
		});

		const link = screen.getByRole('link', {
			name: 'festival.example.org/programme/?year=2026, opens in a new tab',
		});
		expect(link).toHaveTextContent('festival.example.org/programme/?year=2026');
		expect(link.querySelector('[data-icon="socialLink"]')).not.toBeNull();
	});

	it('keeps the port in the address of a link', () => {
		renderAbout({
			social_links: [
				{
					url: 'https://festival.example.org:8443/programme',
					platform: null,
					platform_name: null,
					handle: null,
				},
			],
		});

		expect(
			screen.getByRole('link', { name: 'festival.example.org:8443/programme, opens in a new tab' })
		).toHaveTextContent('festival.example.org:8443/programme');
	});

	it('opens social links in a new tab and tells search engines not to follow them', () => {
		renderAbout({ social_links: [INSTAGRAM] });

		const link = screen.getByRole('link', { name: 'rivers.collective on Instagram, opens in a new tab' });
		expect(link).toHaveAttribute('target', '_blank');
		expect(link).toHaveAttribute('rel', 'nofollow ugc noopener noreferrer');
	});

	it('shows the website as its address and tells search engines not to follow it', () => {
		renderAbout({ home_page: 'https://riverscollective.org/' });

		const link = screen.getByRole('link', { name: 'riverscollective.org' });
		expect(link).toHaveAttribute('href', 'https://riverscollective.org/');
		expect(link).toHaveAttribute('rel', 'nofollow ugc noopener noreferrer');
	});
});

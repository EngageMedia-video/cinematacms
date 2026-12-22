import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { GlobalSearchDropdown } from './GlobalSearchDropdown';
import { GlobalSearchMobileOverlay } from './GlobalSearchMobileOverlay';
import globalSearchQueryClient from './queryClient';

const ENDPOINTS = { '/api/v1/search': 'videos', '/api/v1/playlists': 'playlists', '/api/v1/users': 'members' };

// The shared client retries once after about a second before a section counts as failed.
const AFTER_RETRY = { timeout: 4000 };

const video = (n) => ({ friendly_token: `vid${n}`, title: `Turtle film ${n}`, url: `/view?m=vid${n}` });
const playlist = (n) => ({ title: `Reef list ${n}`, url: `/playlist/p${n}`, user: 'alice', media_count: n });
const member = (n) => ({ username: `diver${n}`, name: `Diver ${n}`, url: `/user/diver${n}` });

function page(items, count = items.length) {
	return { status: 200, body: { results: items, count } };
}

const failed = { status: 500, body: {} };

function stubSearchApi(routes) {
	const fetchMock = vi.fn((url) => {
		const route = routes[ENDPOINTS[new URL(url, 'http://localhost').pathname]];
		if (route instanceof Promise) return route;
		return Promise.resolve({ ok: route.status < 400, status: route.status, json: async () => route.body });
	});
	vi.stubGlobal('fetch', fetchMock);
	return fetchMock;
}

function searchedTerms(fetchMock) {
	return fetchMock.mock.calls.map(([url]) => {
		const params = new URL(url, 'http://localhost').searchParams;
		return params.get('q') ?? params.get('search');
	});
}

const someResults = {
	videos: page([video(1)]),
	playlists: page([playlist(1)]),
	members: page([member(1)]),
};

let track;

beforeEach(() => {
	track = vi.fn();
	window.CinemataAnalytics = { track };
});

afterEach(() => {
	globalSearchQueryClient.clear();
	vi.unstubAllGlobals();
	delete window.CinemataAnalytics;
	document.body.style.overflow = '';
});

describe('GlobalSearchDropdown', () => {
	function renderDropdown() {
		const user = userEvent.setup();
		render(
			<>
				<GlobalSearchDropdown />
				<button type="button">Elsewhere</button>
			</>
		);
		return { user, input: screen.getByRole('combobox', { name: 'Search' }) };
	}

	it('opens with a hint on focus and searches once typing pauses', async () => {
		const fetchMock = stubSearchApi(someResults);
		const { user, input } = renderDropdown();

		expect(input).toHaveAttribute('aria-expanded', 'false');
		await user.click(input);
		expect(input).toHaveAttribute('aria-expanded', 'true');
		expect(screen.getByText('Search Cinemata')).toBeInTheDocument();

		await user.type(input, 'turtle');

		expect(await screen.findByRole('region', { name: 'Videos' })).toHaveTextContent('Turtle film 1');
		expect(screen.getByRole('region', { name: 'Playlists' })).toHaveTextContent('Reef list 1');
		expect(screen.getByRole('region', { name: 'Members' })).toHaveTextContent('Diver 1');
		expect(searchedTerms(fetchMock)).toEqual(['turtle', 'turtle', 'turtle']);
	});

	it('shows a loading state while the search is in flight', async () => {
		let answer;
		const pending = new Promise((resolve) => {
			answer = resolve;
		});
		stubSearchApi({ videos: pending, playlists: pending, members: pending });
		const { user, input } = renderDropdown();

		await user.type(input, 'reef');

		expect(await screen.findByRole('status')).toHaveTextContent('Searching...');
		await act(async () => answer({ ok: true, status: 200, json: async () => ({ results: [], count: 0 }) }));
		expect(await screen.findByText('No results for “reef”')).toBeInTheDocument();
	});

	it('shows an empty state and records the search that found nothing', async () => {
		stubSearchApi({ videos: page([]), playlists: page([]), members: page([]) });
		const { user, input } = renderDropdown();

		await user.type(input, 'zzqx');

		expect(await screen.findByText('No results for “zzqx”')).toBeInTheDocument();
		expect(screen.getByText('Try a different keyword or check the spelling.')).toBeInTheDocument();
		expect(track).toHaveBeenCalledWith('search_no_results');
	});

	it('reports a failed search when every section fails', async () => {
		stubSearchApi({ videos: failed, playlists: failed, members: failed });
		const { user, input } = renderDropdown();

		await user.type(input, 'reef');

		expect(await screen.findByText('Search failed', {}, AFTER_RETRY)).toBeInTheDocument();
		expect(screen.getByText('Check your connection and try again.')).toBeInTheDocument();
		expect(track).not.toHaveBeenCalledWith('search_no_results');
	});

	it('keeps the sections that loaded when one section fails', async () => {
		stubSearchApi({ ...someResults, playlists: failed });
		const { user, input } = renderDropdown();

		await user.type(input, 'reef');

		const playlists = await screen.findByRole('region', { name: 'Playlists' }, AFTER_RETRY);
		await waitFor(() => expect(playlists).toHaveTextContent("Couldn't load playlists."), AFTER_RETRY);
		expect(screen.getByRole('region', { name: 'Videos' })).toHaveTextContent('Turtle film 1');
		expect(screen.getByRole('region', { name: 'Members' })).toHaveTextContent('Diver 1');
	});

	it('links to the full results only for sections with more than four matches', async () => {
		stubSearchApi({
			videos: page([1, 2, 3, 4].map(video), 9),
			playlists: page([1, 2, 3, 4].map(playlist), 12),
			members: page([1, 2, 3, 4].map(member), 4),
		});
		const { user, input } = renderDropdown();

		await user.type(input, 'sea turtle');

		const videos = await screen.findByRole('region', { name: 'Videos' });
		expect(within(videos).getAllByRole('listitem')).toHaveLength(4);
		expect(within(videos).getByRole('link', { name: /show more/i })).toHaveAttribute(
			'href',
			'/search?q=sea%20turtle'
		);
		// Playlists have no full results page to link to.
		expect(
			within(screen.getByRole('region', { name: 'Playlists' })).queryByRole('link', { name: /show more/i })
		).toBeNull();
		expect(
			within(screen.getByRole('region', { name: 'Members' })).queryByRole('link', { name: /show more/i })
		).toBeNull();
	});

	it('links members to the directory search when there are more than four', async () => {
		stubSearchApi({ videos: page([]), playlists: page([]), members: page([1, 2, 3, 4].map(member), 30) });
		const { user, input } = renderDropdown();

		await user.type(input, 'diver & co');

		const members = await screen.findByRole('region', { name: 'Members' });
		expect(within(members).getByRole('link', { name: /show more/i })).toHaveAttribute(
			'href',
			'/members?search=diver%20%26%20co'
		);
		expect(screen.queryByRole('region', { name: 'Videos' })).toBeNull();
	});

	it('goes to the search page with the trimmed query on Enter', async () => {
		stubSearchApi(someResults);
		vi.stubGlobal('location', { ...window.location, href: '' });
		const { user, input } = renderDropdown();

		await user.type(input, '  my film {Enter}');

		expect(window.location.href).toBe('/search?q=my%20film');
		expect(track).toHaveBeenCalledWith('search_submit');
	});

	it('does nothing when a blank query is submitted', async () => {
		vi.stubGlobal('location', { ...window.location, href: '' });
		const { user, input } = renderDropdown();

		await user.type(input, '   {Enter}');

		expect(window.location.href).toBe('');
		expect(track).not.toHaveBeenCalled();
	});

	it('closes on Escape and on a press outside it', async () => {
		stubSearchApi(someResults);
		const { user, input } = renderDropdown();

		await user.click(input);
		await user.keyboard('{Escape}');
		expect(input).toHaveAttribute('aria-expanded', 'false');

		await user.type(input, 'x');
		expect(input).toHaveAttribute('aria-expanded', 'true');
		await user.click(screen.getByRole('button', { name: 'Elsewhere' }));
		expect(input).toHaveAttribute('aria-expanded', 'false');
	});

	it('closes when a result is picked', async () => {
		stubSearchApi(someResults);
		// jsdom cannot navigate, so stop the link once React has handled the click.
		const stopNavigation = (event) => event.preventDefault();
		document.addEventListener('click', stopNavigation);
		try {
			const { user, input } = renderDropdown();

			await user.type(input, 'turtle');
			await user.click(await screen.findByRole('link', { name: /Turtle film 1/ }));

			expect(input).toHaveAttribute('aria-expanded', 'false');
		} finally {
			document.removeEventListener('click', stopNavigation);
		}
	});
});

describe('GlobalSearchMobileOverlay', () => {
	it('renders nothing while closed', () => {
		render(<GlobalSearchMobileOverlay isOpen={false} onClose={vi.fn()} />);

		expect(screen.queryByRole('dialog')).toBeNull();
	});

	it('takes focus and locks page scrolling while open, then restores it', async () => {
		document.body.style.overflow = 'scroll';
		const onClose = vi.fn();
		const { rerender } = render(<GlobalSearchMobileOverlay isOpen onClose={onClose} />);

		const dialog = screen.getByRole('dialog', { name: 'Search' });
		await waitFor(() => expect(within(dialog).getByRole('searchbox', { name: 'Search' })).toHaveFocus());
		expect(document.body.style.overflow).toBe('hidden');
		expect(within(dialog).getByText('Search Cinemata')).toBeInTheDocument();

		rerender(<GlobalSearchMobileOverlay isOpen={false} onClose={onClose} />);
		expect(document.body.style.overflow).toBe('scroll');
	});

	it('closes from the back button and from Escape', async () => {
		const user = userEvent.setup();
		const onClose = vi.fn();
		render(<GlobalSearchMobileOverlay isOpen onClose={onClose} />);

		await user.click(screen.getByRole('button', { name: 'Close search' }));
		await user.keyboard('{Escape}');

		expect(onClose).toHaveBeenCalledTimes(2);
	});

	it('shows results and closes when one is picked', async () => {
		stubSearchApi(someResults);
		const stopNavigation = (event) => event.preventDefault();
		document.addEventListener('click', stopNavigation);
		try {
			const user = userEvent.setup();
			const onClose = vi.fn();
			render(<GlobalSearchMobileOverlay isOpen onClose={onClose} />);

			await user.type(screen.getByRole('searchbox', { name: 'Search' }), 'diver');
			await user.click(await screen.findByRole('link', { name: /Diver 1/ }));

			expect(onClose).toHaveBeenCalledTimes(1);
		} finally {
			document.removeEventListener('click', stopNavigation);
		}
	});

	it('goes to the search page on submit', async () => {
		vi.stubGlobal('location', { ...window.location, href: '' });
		stubSearchApi(someResults);
		const user = userEvent.setup();
		render(<GlobalSearchMobileOverlay isOpen onClose={vi.fn()} />);

		await user.type(screen.getByRole('searchbox', { name: 'Search' }), 'reef film{Enter}');

		expect(window.location.href).toBe('/search?q=reef%20film');
		expect(track).toHaveBeenCalledWith('search_submit');
	});
});

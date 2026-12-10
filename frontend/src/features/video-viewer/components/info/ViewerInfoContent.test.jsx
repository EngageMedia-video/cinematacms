import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import * as PageActions from '../../../../static/js/pages/_PageActions';
import ViewerInfoContent from './ViewerInfoContent.jsx';

const storeMocks = vi.hoisted(() => {
	const state = {
		communityImpacts: {},
		contentSensitivity: [],
		countries: [],
		htmlInDescription: false,
		summary: '',
		topics: [],
	};
	const member = {
		is: { anonymous: false },
		can: {
			deleteMedia: false,
			editMedia: false,
			editSubtitle: false,
			saveMedia: true,
		},
	};

	return {
		member,
		state,
		pageStore: {
			get: vi.fn((key) => {
				if (key === 'config-options') {
					return {
						pages: {
							media: {
								categoriesWithTitle: false,
								htmlInDescription: state.htmlInDescription,
							},
						},
					};
				}

				if (key === 'config-enabled') {
					return {
						taxonomies: {
							categories: { enabled: true },
							tags: { enabled: true },
						},
					};
				}

				if (key === 'config-media-item') {
					return { displayAuthor: false };
				}

				return null;
			}),
		},
		mediaPageStore: {
			get: vi.fn((key) => {
				if (key === 'media-content-sensitivity') return state.contentSensitivity;
				if (key === 'media-countries') return state.countries;
				if (key === 'media-topics') return state.topics;
				if (key === 'media-data') return { edit_url: '/edit', media_type: 'video', ratings_info: [] };
				if (key === 'media-license-info') return null;
				if (key === 'display-media-license-info') return false;
				if (key === 'media-production-company') return null;
				if (key === 'media-website') return null;
				if (key === 'media-languages') return [];
				if (key === 'media-categories') return [];
				if (key === 'media-tags') return [];
				if (key === 'media-summary') return state.summary;
				if (key === 'media-url') return '/media/test';
				if (key === 'media-type') return 'video';
				if (key === 'community-impacts') return state.communityImpacts;
				return null;
			}),
			on: vi.fn(),
			removeListener: vi.fn(),
		},
		reset() {
			member.is.anonymous = false;
			state.communityImpacts = {};
			state.contentSensitivity = [];
			state.countries = [];
			state.htmlInDescription = false;
			state.summary = '';
			state.topics = [];
			this.pageStore.get.mockClear();
			this.mediaPageStore.get.mockClear();
			this.mediaPageStore.on.mockClear();
			this.mediaPageStore.removeListener.mockClear();
		},
	};
});

vi.mock('../../../../static/js/pages/_PageStore', () => ({
	default: storeMocks.pageStore,
}));

vi.mock('../../../../static/js/pages/_PageActions', () => ({
	addNotification: vi.fn(),
}));

vi.mock('../../../../static/js/pages/MediaPage/store.js', () => ({
	default: storeMocks.mediaPageStore,
}));

vi.mock('../../../../static/js/pages/MediaPage/actions.js', () => ({
	removeMedia: vi.fn(),
}));

vi.mock('../../../../static/js/contexts/UserContext', async () => {
	const ReactModule = await import('react');
	return {
		default: ReactModule.createContext(storeMocks.member),
		UserConsumer: ({ children }) => children(storeMocks.member),
	};
});

vi.mock('../../../../static/js/contexts/PlaylistsContext', async () => {
	const ReactModule = await import('react');
	return {
		default: ReactModule.createContext({ mediaTypes: ['video', 'audio'] }),
	};
});

vi.mock('../actions/MediaSaveButton', () => ({
	SaveToPlaylistDialog: ({ open }) => (open ? <div role="dialog" aria-label="Save to playlist" /> : null),
}));

vi.mock('../../../../static/js/contexts/SiteContext', async () => {
	const ReactModule = await import('react');
	return {
		default: ReactModule.createContext({ url: '' }),
	};
});

function renderViewerInfoContent(overrides = {}) {
	return render(
		<ViewerInfoContent
			author={{
				isManager: false,
				isTrusted: false,
				name: 'Test Author',
				thumb: '',
				url: '/members/test-author',
			}}
			description={overrides.description ?? ''}
			published="2026-05-31"
			yearProduced=""
		/>
	);
}

function emitMediaPageEvent(eventName, ...args) {
	const handler = storeMocks.mediaPageStore.on.mock.calls.findLast(([name]) => name === eventName)?.[1];

	act(() => handler(...args));
}

describe('ViewerInfoContent', () => {
	beforeEach(() => {
		storeMocks.reset();
		vi.mocked(PageActions.addNotification).mockClear();
	});

	describe('community impact feedback', () => {
		it.each([
			['community_impact_submit', 'approved', 'Impact added.', 'communityImpactSubmit'],
			['community_impact_submit', 'waiting_approval', 'Impact submitted for review.', 'communityImpactSubmit'],
			['community_impact_update', 'approved', 'Changes saved.', 'communityImpactUpdate'],
			[
				'community_impact_update',
				'waiting_approval',
				'Changes saved and sent for review.',
				'communityImpactUpdate',
			],
		])('shows a toast after %s leaves the impact %s', (eventName, status, message, notificationId) => {
			renderViewerInfoContent();

			emitMediaPageEvent(eventName, 'impact-uid', status);

			expect(PageActions.addNotification).toHaveBeenCalledWith(message, notificationId);
			expect(screen.queryByText(message)).not.toBeInTheDocument();
		});

		it('shows a toast after an impact is deleted', () => {
			renderViewerInfoContent();

			emitMediaPageEvent('community_impact_delete', 'impact-uid');

			expect(PageActions.addNotification).toHaveBeenCalledWith('Impact deleted.', 'communityImpactDelete');
		});

		it('tells the film owner their thanks were sent', () => {
			renderViewerInfoContent();

			emitMediaPageEvent('community_impact_thank', 'impact-uid', 'Dewi Lestari');

			expect(PageActions.addNotification).toHaveBeenCalledWith(
				'Thanks sent to Dewi Lestari.',
				'communityImpactThank'
			);
		});

		it('tells the film owner when their thanks could not be sent', () => {
			renderViewerInfoContent();

			emitMediaPageEvent('community_impact_thank_fail', 'impact-uid');

			expect(PageActions.addNotification).toHaveBeenCalledWith(
				'Your thanks could not be sent. Please try again.',
				'communityImpactThankFail'
			);
		});
	});

	it('shows content sensitivity below topic metadata when present', () => {
		storeMocks.state.topics = [{ title: 'Labor Rights', url: '/topics/labor-rights' }];
		storeMocks.state.contentSensitivity = [{ title: 'Graphic Violence' }, { title: 'Strong Language' }];

		renderViewerInfoContent();

		const topicLabel = screen.getByText('Topic');
		const contentSensitivityLabel = screen.getByText('Content Sensitivity');

		expect(screen.getByText('Labor Rights')).toBeInTheDocument();
		expect(screen.getByText(/Graphic Violence/)).toBeInTheDocument();
		expect(screen.getByText(/Strong Language/)).toBeInTheDocument();
		expect(topicLabel.compareDocumentPosition(contentSensitivityLabel) & Node.DOCUMENT_POSITION_FOLLOWING).toBe(
			Node.DOCUMENT_POSITION_FOLLOWING
		);
	});

	it('omits content sensitivity metadata when no values are available', () => {
		storeMocks.state.topics = [{ title: 'Labor Rights', url: '/topics/labor-rights' }];

		renderViewerInfoContent();

		expect(screen.queryByText('Content Sensitivity')).not.toBeInTheDocument();
	});

	it('shows the country of origin linked to its country listing', () => {
		storeMocks.state.countries = [{ title: 'Philippines', url: '/search?country=Philippines' }];

		renderViewerInfoContent();

		expect(screen.getByText('Country of origin')).toBeInTheDocument();

		const countryLink = screen.getByRole('link', { name: 'Philippines' });

		expect(countryLink).toHaveAttribute('href', '/search?country=Philippines');
		expect(countryLink).toHaveClass('text-text-link');
	});

	it('shows the country of origin as plain text when no listing exists', () => {
		storeMocks.state.countries = [{ title: 'Philippines' }];

		renderViewerInfoContent();

		expect(screen.getByText('Country of origin')).toBeInTheDocument();
		expect(screen.queryByRole('link', { name: 'Philippines' })).not.toBeInTheDocument();
		expect(screen.getByText('Philippines')).toBeInTheDocument();
	});

	it('omits the country of origin when no country is available', () => {
		renderViewerInfoContent();

		expect(screen.queryByText('Country of origin')).not.toBeInTheDocument();
	});

	describe('opening tab', () => {
		afterEach(() => {
			window.history.replaceState(null, '', '/');
		});

		it('opens on About the Film & Maker', () => {
			renderViewerInfoContent();

			expect(screen.getByRole('tab', { name: 'ABOUT THE FILM & MAKER' })).toHaveAttribute(
				'aria-selected',
				'true'
			);
		});

		it('opens on Community Impact when a notification links to it', () => {
			window.history.replaceState(null, '', '/view?m=abc&tab=impact');
			const scrollIntoView = vi.fn();
			Element.prototype.scrollIntoView = scrollIntoView;

			renderViewerInfoContent();

			expect(screen.getByRole('tab', { name: 'COMMUNITY IMPACT' })).toHaveAttribute('aria-selected', 'true');
			expect(scrollIntoView).toHaveBeenCalledWith({ block: 'start' });
			delete Element.prototype.scrollIntoView;
		});
	});

	describe('playlists on the Community Impact tab', () => {
		async function openImpactTab() {
			const user = userEvent.setup();
			renderViewerInfoContent();
			await user.click(screen.getByRole('tab', { name: 'COMMUNITY IMPACT' }));
			return user;
		}

		it('opens the save-to-playlist dialog from the empty PLAYLISTS card', async () => {
			const user = await openImpactTab();

			expect(screen.getByText('Not in Playlist')).toBeVisible();
			await user.click(screen.getByRole('button', { name: 'ADD TO PLAYLIST' }));

			expect(screen.getByRole('dialog', { name: 'Save to playlist' })).toBeInTheDocument();
		});

		it('offers no ADD TO PLAYLIST button to a signed-out visitor', async () => {
			storeMocks.member.is.anonymous = true;

			await openImpactTab();

			expect(screen.getByText('Not in Playlist')).toBeVisible();
			expect(screen.queryByRole('button', { name: 'ADD TO PLAYLIST' })).not.toBeInTheDocument();
		});

		it('lists a playlist the viewer just saved the film to', async () => {
			await openImpactTab();

			storeMocks.state.communityImpacts = {
				saves: {
					playlists: [{ friendly_token: 'pl1', title: 'Weekend Watchlist', url: '/playlists/pl1' }],
					totalCount: { playlists: 1 },
				},
			};
			emitMediaPageEvent('media_playlist_addition_completed', 'pl1');

			expect(screen.getByRole('link', { name: 'Weekend Watchlist' })).toHaveAttribute('href', '/playlists/pl1');
			expect(screen.queryByText('Not in Playlist')).not.toBeInTheDocument();
		});
	});

	describe('short description', () => {
		it('labels a non-empty summary as a short description', () => {
			storeMocks.state.summary = 'A fishing village resists a coal plant.';

			const { container } = renderViewerInfoContent();

			expect(screen.getByRole('heading', { name: 'Short Description' })).toBeInTheDocument();
			expect(screen.getByText('A fishing village resists a coal plant.')).toBeInTheDocument();
			expect(container).not.toHaveTextContent(/log\s*line/i);
		});

		it('omits the heading and helper text when the summary is empty', () => {
			renderViewerInfoContent();

			expect(screen.queryByRole('heading', { name: 'Short Description' })).not.toBeInTheDocument();
			expect(screen.queryByText(/80 words or fewer/)).not.toBeInTheDocument();
		});
	});

	it('preserves paragraph breaks in more information and credits text', () => {
		const description = 'Director statement.\n\nCredits and thanks.';

		renderViewerInfoContent({ description });

		const moreInformation = screen.getByText(
			(_, element) => element?.tagName === 'P' && element.textContent === description
		);

		expect(moreInformation).toHaveClass('whitespace-pre-wrap');
		expect(moreInformation.textContent).toBe(description);
	});

	describe('links in user-supplied text', () => {
		it('links a bare URL in more information and credits', () => {
			renderViewerInfoContent({ description: 'Full credits at https://cinemata.org/credits.' });

			const link = screen.getByRole('link', { name: 'https://cinemata.org/credits' });
			expect(link).toHaveAttribute('href', 'https://cinemata.org/credits');
			expect(link).toHaveAttribute('rel', 'nofollow noopener');
			expect(link).not.toHaveAttribute('target');
		});

		it('links a bare URL in the synopsis', () => {
			storeMocks.state.summary = 'Made with www.engagemedia.org';

			renderViewerInfoContent();

			expect(screen.getByRole('link', { name: 'www.engagemedia.org' })).toHaveAttribute(
				'href',
				'https://www.engagemedia.org/'
			);
		});

		it('escapes markup before linking, even when HTML descriptions are enabled', () => {
			storeMocks.state.htmlInDescription = true;
			storeMocks.state.summary = '<b>Bold</b> synopsis';
			const description = '<img src="x" onerror="alert(1)"> See https://cinemata.org';

			const { container } = renderViewerInfoContent({ description });

			expect(container.querySelector('img')).toBeNull();
			expect(container.querySelector('b')).toBeNull();
			expect(screen.getByText(/<b>Bold<\/b> synopsis/)).toBeInTheDocument();
			expect(screen.getByRole('link', { name: 'https://cinemata.org' })).toBeInTheDocument();
		});

		it('links a timestamp in the description to that moment of the media', () => {
			renderViewerInfoContent({ description: 'The river scene starts at 1:05.' });

			expect(screen.getByRole('link', { name: '1:05' })).toHaveAttribute('href', '/media/test?t=65');
		});

		it('links feature-length and hour timestamps in the description', () => {
			renderViewerInfoContent({ description: 'Part two starts at 75:30, the epilogue at 1:42:05.' });

			expect(screen.getByRole('link', { name: '75:30' })).toHaveAttribute('href', '/media/test?t=4530');
			expect(screen.getByRole('link', { name: '1:42:05' })).toHaveAttribute('href', '/media/test?t=6125');
		});

		it('keeps a timestamp inside a URL as part of the link', () => {
			renderViewerInfoContent({ description: 'Excerpt: https://example.org/clip?t=1:30' });

			expect(screen.getByRole('link', { name: 'https://example.org/clip?t=1:30' })).toBeInTheDocument();
			expect(screen.queryByRole('link', { name: '1:30' })).not.toBeInTheDocument();
		});
	});
});

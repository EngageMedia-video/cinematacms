import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { RelatedMedia } from './RelatedMedia';

const storeMocks = vi.hoisted(() => {
	const listeners = new Map();
	const state = {
		initialSize: 2,
		mediaType: 'image',
		mediaData: null,
	};

	return {
		state,
		pageStore: {
			get: vi.fn((key) => {
				if (key === 'config-options') {
					return { pages: { media: { related: { initialSize: state.initialSize } } } };
				}

				if (key === 'config-media-item') {
					return { displayViews: true };
				}

				return null;
			}),
		},
		mediaPageStore: {
			get: vi.fn((key) => {
				if (key === 'media-type') return state.mediaType;
				if (key === 'media-data') return state.mediaData;
				return null;
			}),
			on: vi.fn((eventName, callback) => {
				listeners.set(eventName, [...(listeners.get(eventName) || []), callback]);
			}),
			removeListener: vi.fn((eventName, callback) => {
				listeners.set(
					eventName,
					(listeners.get(eventName) || []).filter((listener) => listener !== callback)
				);
			}),
			emit(eventName) {
				(listeners.get(eventName) || []).forEach((listener) => listener());
			},
		},
		reset() {
			listeners.clear();
			state.initialSize = 2;
			state.mediaType = 'image';
			state.mediaData = null;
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

vi.mock('../../../../static/js/pages/MediaPage/store.js', () => ({
	default: storeMocks.mediaPageStore,
}));

vi.mock('../../../shared/components/MovieItem/MovieItem', () => ({
	HorizontalMovieItem: ({ title, badge, badgeColor, previewSrc }) => (
		<article data-preview-src={previewSrc}>
			{title}
			{badge ? (
				<span data-testid="badge" data-badge-color={badgeColor}>
					{badge}
				</span>
			) : null}
		</article>
	),
}));

vi.mock('../../../home/utils/mediaList', () => ({
	getMediaDurationLabel: () => null,
}));

vi.mock('../../utils/mediaCardMetadata', async (importOriginal) => ({
	...(await importOriginal()),
	buildMetadata: () => [],
	getAuthorLink: () => null,
	getAuthorName: () => null,
}));

function makeRelatedMedia(count) {
	return Array.from({ length: count }, (_, index) => ({
		friendly_token: `media-${index + 1}`,
		title: `Media ${index + 1}`,
		url: `/media/${index + 1}`,
		thumbnail_url: `/thumb-${index + 1}.jpg`,
	}));
}

describe('RelatedMedia', () => {
	let triggerIntersection;
	let observe;
	let disconnect;

	beforeEach(() => {
		storeMocks.reset();
		observe = vi.fn();
		disconnect = vi.fn();
		triggerIntersection = null;

		globalThis.IntersectionObserver = vi.fn(function IntersectionObserverMock(callback) {
			triggerIntersection = callback;
			return { observe, disconnect };
		});
	});

	it('loads the next related media page when the bottom sentinel enters view', () => {
		storeMocks.state.mediaData = { related_media: makeRelatedMedia(5) };

		render(<RelatedMedia hideFirst={false} />);

		expect(screen.getByText('Media 1')).toBeVisible();
		expect(screen.getByText('Media 2')).toBeVisible();
		expect(screen.queryByText('Media 3')).not.toBeInTheDocument();
		expect(screen.queryByText('SHOW MORE')).not.toBeInTheDocument();
		expect(observe).toHaveBeenCalledTimes(1);

		act(() => {
			triggerIntersection([{ isIntersecting: true }]);
		});

		expect(screen.getByText('Media 3')).toBeVisible();
		expect(screen.getByText('Media 4')).toBeVisible();
		expect(screen.queryByText('Media 5')).not.toBeInTheDocument();

		act(() => {
			triggerIntersection([{ isIntersecting: true }]);
		});

		expect(screen.getByText('Media 5')).toBeVisible();
	});

	describe('beside the film column', () => {
		let resize;
		let restoreRect;
		let frameSpy;

		// Lays the sidebar out to the right of a 500px-tall film column: the list starts at
		// y=100 and each card is 100px tall.
		function layOut({ column }) {
			const original = HTMLElement.prototype.getBoundingClientRect;
			HTMLElement.prototype.getBoundingClientRect = function getBoundingClientRect() {
				if (this.dataset.testid === 'film-column') return column;
				if (this.tagName === 'ARTICLE') {
					const index = Array.from(this.parentElement.children).indexOf(this);
					return { left: 620, right: 900, top: 100 + index * 100, bottom: 200 + index * 100 };
				}
				if (this.querySelector(':scope > article')) return { left: 620, right: 900, top: 100, bottom: 100 };
				return original.call(this);
			};
			restoreRect = () => {
				HTMLElement.prototype.getBoundingClientRect = original;
			};
		}

		function renderBeside(count) {
			const column = document.createElement('div');
			column.dataset.testid = 'film-column';
			document.body.appendChild(column);
			storeMocks.state.mediaData = { related_media: makeRelatedMedia(count) };

			return render(<RelatedMedia hideFirst={false} fillBeside={column} />);
		}

		beforeEach(() => {
			resize = null;
			globalThis.ResizeObserver = vi.fn(function ResizeObserverMock(callback) {
				resize = () => act(() => callback([]));
				return { observe: vi.fn(), disconnect: vi.fn() };
			});
			frameSpy = vi.spyOn(window, 'requestAnimationFrame').mockImplementation((callback) => {
				callback();
				return 1;
			});
		});

		afterEach(() => {
			restoreRect?.();
			delete globalThis.ResizeObserver;
			frameSpy.mockRestore();
			document.body.innerHTML = '';
		});

		function relatedList() {
			return screen.getAllByRole('article')[0].parentElement;
		}

		function lastObserverRoot() {
			return globalThis.IntersectionObserver.mock.calls.at(-1)[1].root;
		}

		it('scrolls the list beside the film, ends it level with the film, and loads more inside it', () => {
			layOut({ column: { left: 0, right: 600, top: 0, bottom: 500 } });

			renderBeside(10);
			resize();

			expect(relatedList()).toHaveStyle({ maxHeight: '400px' });
			expect(relatedList()).toHaveClass('overflow-y-auto', 'overscroll-contain');
			expect(lastObserverRoot()).toBe(relatedList());
			expect(screen.getAllByRole('article')).toHaveLength(2);

			act(() => {
				triggerIntersection([{ isIntersecting: true }]);
			});

			expect(screen.getAllByRole('article')).toHaveLength(4);
		});

		it('moves a scrollbar that takes room into the sidebar padding, so the cards keep their width', () => {
			layOut({ column: { left: 0, right: 600, top: 0, bottom: 500 } });
			const isList = (element) => Boolean(element.querySelector(':scope > article'));
			const offsetWidth = vi
				.spyOn(HTMLElement.prototype, 'offsetWidth', 'get')
				.mockImplementation(function getOffsetWidth() {
					return isList(this) ? 300 : 0;
				});
			const clientWidth = vi
				.spyOn(Element.prototype, 'clientWidth', 'get')
				.mockImplementation(function getClientWidth() {
					return isList(this) ? 285 : 0;
				});

			try {
				renderBeside(10);
				resize();

				expect(relatedList().style.marginRight).toBe('calc(-0.125rem - 15px)');
			} finally {
				offsetWidth.mockRestore();
				clientWidth.mockRestore();
			}
		});

		it('keeps room for a few cards when the comments above already reach the bottom of the film', () => {
			layOut({ column: { left: 0, right: 600, top: 0, bottom: 50 } });

			renderBeside(10);
			resize();

			expect(relatedList()).toHaveStyle({ maxHeight: '300px' });
		});

		it('loads more as the page scrolls once the sidebar wraps below the film', () => {
			layOut({ column: { left: 0, right: 900, top: 0, bottom: 500 } });

			renderBeside(10);
			resize();

			expect(relatedList().style.maxHeight).toBe('');
			expect(relatedList()).not.toHaveClass('overflow-y-auto');
			expect(lastObserverRoot()).toBeNull();
			expect(document.querySelector('[data-load-more]')).not.toBeNull();
		});
	});

	it('shows the first category as a badge, matching the homepage tile', () => {
		storeMocks.state.mediaData = {
			related_media: [
				{
					friendly_token: 'with-category',
					title: 'Has Category',
					url: '/media/with-category',
					thumbnail_url: '/thumb-a.jpg',
					categories_info: [
						{ title: 'Documentary', color: 'bg/secondary' },
						{ title: 'Experimental', color: 'bg/primary' },
					],
				},
				{
					friendly_token: 'no-category',
					title: 'No Category',
					url: '/media/no-category',
					thumbnail_url: '/thumb-b.jpg',
				},
			],
		};

		render(<RelatedMedia hideFirst={false} />);

		const badges = screen.getAllByTestId('badge');
		expect(badges).toHaveLength(1);
		expect(badges[0]).toHaveTextContent('Documentary');
		expect(badges[0]).toHaveAttribute('data-badge-color', 'bg/secondary');
	});

	it('gives each related card its own preview URL, or an empty one when it has none', () => {
		storeMocks.state.mediaData = {
			related_media: [
				{ ...makeRelatedMedia(1)[0], preview_url: '/media/encoded/first.gif?v=1' },
				{ friendly_token: 'media-2', title: 'Media 2', url: '/media/2', thumbnail_url: '/thumb-2.jpg' },
			],
		};

		render(<RelatedMedia />);

		expect(screen.getAllByRole('article').map((card) => card.getAttribute('data-preview-src'))).toEqual([
			'/media/encoded/first.gif?v=1',
			'',
		]);
	});
});

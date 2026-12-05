import React, { useCallback, useEffect, useRef, useState } from 'react';
import PropTypes from 'prop-types';

import PageStore from '../../../../static/js/pages/_PageStore';
import MediaPageStore from '../../../../static/js/pages/MediaPage/store.js';

import { HorizontalMovieItem } from '../../../shared/components/MovieItem/MovieItem';
import { cn } from '../../../shared/utils/classNames';
import { getMediaDurationLabel } from '../../../home/utils/mediaList';
import { buildMetadata, getAuthorLink, getAuthorName, getCategoryBadge } from '../../utils/mediaCardMetadata';

// Beside the film, the scrolling list never gets shorter than this many cards, however
// tall the comments above it grow.
const MIN_VISIBLE_CARDS = 3;

// The height of `count` cards of `list`, measured from the cards rendered so far.
function cardsHeight(list, count) {
	const cards = Array.from(list.children).filter((child) => !child.hasAttribute('data-load-more'));
	if (!cards.length) {
		return 0;
	}

	const gap = parseFloat(window.getComputedStyle(list).rowGap) || 0;
	const first = cards[0].getBoundingClientRect();
	const last = cards[cards.length - 1].getBoundingClientRect();
	const step = (last.bottom - first.top + gap) / cards.length;

	return Math.max(0, step * count - gap);
}

function readRelatedMedia() {
	const md = MediaPageStore.get('media-data');
	return md?.related_media?.length ? md.related_media : null;
}

/**
 * Related media under Up next. While the sidebar sits beside the film's column
 * (`fillBeside`), the list scrolls on its own and ends level with that column, so the
 * page grows no taller than the film and leaves no blank space under it. The list loads
 * more as it scrolls. Once the sidebar wraps below the film, it loads more as the page
 * scrolls.
 */
export function RelatedMedia({ fillBeside = null, hideFirst = true }) {
	const [items, setItems] = useState(readRelatedMedia());
	const [mediaType, setMediaType] = useState(MediaPageStore.get('media-type'));
	const initialSize = PageStore.get('config-options').pages.media.related.initialSize;
	const [visibleCount, setVisibleCount] = useState(initialSize);
	const loadMoreRef = useRef(null);
	const listRef = useRef(null);
	// While the sidebar sits beside the film's column: the list's maximum height and the
	// width of its scrollbar. Null while the sidebar is below the film.
	const [besideBox, setBesideBox] = useState(null);

	useEffect(() => {
		function onMediaDataLoad() {
			setMediaType(MediaPageStore.get('media-type'));
			setItems(readRelatedMedia());
			setVisibleCount(initialSize);
		}

		MediaPageStore.on('loaded_media_data', onMediaDataLoad);
		return () => MediaPageStore.removeListener('loaded_media_data', onMediaDataLoad);
	}, [initialSize]);

	const hideViews = !PageStore.get('config-media-item').displayViews;
	const mediaItems = items?.length ? items : [];
	const relatedItems =
		hideFirst && (mediaType === 'video' || mediaType === 'audio') ? mediaItems.slice(1) : mediaItems;
	const scrollsBeside = besideBox !== null;
	const displayItems = relatedItems.slice(0, visibleCount);
	const hasMoreItems = visibleCount < relatedItems.length;
	const hasItems = displayItems.length > 0;

	useEffect(() => {
		const list = listRef.current;

		if (!fillBeside || !list || typeof ResizeObserver === 'undefined') {
			setBesideBox(null);
			return undefined;
		}

		let frame = 0;

		function measure() {
			const column = fillBeside.getBoundingClientRect();
			const listBox = list.getBoundingClientRect();
			const beside = listBox.left >= column.right - 1 || listBox.right <= column.left + 1;

			if (!beside) {
				setBesideBox(null);
				return;
			}

			// The sidebar's own bottom padding stays inside the film column's height.
			const sidebarPadding = parseFloat(window.getComputedStyle(list.parentElement).paddingBottom) || 0;
			const room = column.bottom - sidebarPadding - listBox.top;
			const height = Math.floor(Math.max(room, cardsHeight(list, MIN_VISIBLE_CARDS)));
			// Zero where scrollbars overlay the content, as on macOS by default.
			const scrollbar = list.offsetWidth - list.clientWidth;
			setBesideBox((current) =>
				current?.height === height && current?.scrollbar === scrollbar ? current : { height, scrollbar }
			);
		}

		// Measuring after layout keeps the observer from reporting its own resize loop.
		function scheduleMeasure() {
			window.cancelAnimationFrame(frame);
			frame = window.requestAnimationFrame(measure);
		}

		const observer = new ResizeObserver(scheduleMeasure);
		observer.observe(fillBeside);
		// The sidebar grows as the comments above the list load.
		observer.observe(list.parentElement ?? list);
		// The list narrows when its scrollbar appears.
		observer.observe(list);
		scheduleMeasure();

		return () => {
			window.cancelAnimationFrame(frame);
			observer.disconnect();
		};
	}, [fillBeside, hasItems]);

	const loadNextPage = useCallback(() => {
		setVisibleCount((currentVisibleCount) => Math.min(currentVisibleCount + initialSize, relatedItems.length));
	}, [initialSize, relatedItems.length]);

	useEffect(() => {
		const loadMoreElement = loadMoreRef.current;

		if (!hasMoreItems || !loadMoreElement) return undefined;

		// Beside the film the list scrolls on its own, so the end of the list is watched
		// inside it rather than in the page.
		const scroller = scrollsBeside ? listRef.current : null;

		if (typeof IntersectionObserver === 'undefined') {
			const scrollTarget = scroller ?? window;

			function onScroll() {
				const bottom = scroller ? scroller.getBoundingClientRect().bottom : window.innerHeight;
				if (loadMoreElement.getBoundingClientRect().top <= bottom) {
					loadNextPage();
				}
			}

			scrollTarget.addEventListener('scroll', onScroll, { passive: true });
			window.addEventListener('resize', onScroll);
			onScroll();

			return () => {
				scrollTarget.removeEventListener('scroll', onScroll);
				window.removeEventListener('resize', onScroll);
			};
		}

		const observer = new IntersectionObserver(
			(entries) => {
				if (entries.some((entry) => entry.isIntersecting)) {
					loadNextPage();
				}
			},
			{ root: scroller }
		);

		observer.observe(loadMoreElement);

		return () => observer.disconnect();
	}, [hasMoreItems, loadNextPage, scrollsBeside, visibleCount]);

	if (!displayItems.length) return null;

	return (
		<div
			ref={listRef}
			className={cn(
				'flex flex-col gap-size-20 mt-6 items-start',
				// The padding keeps the cards' focus rings inside the scrolling box.
				scrollsBeside && '-ml-0.5 overflow-y-auto overscroll-contain p-0.5'
			)}
			style={
				scrollsBeside
					? {
							maxHeight: besideBox.height,
							// The right margin is inline because the utilities are !important. A
							// scrollbar that takes room moves into the sidebar's right padding, so
							// the cards keep their width.
							marginRight: `calc(-0.125rem - ${besideBox.scrollbar}px)`,
						}
					: undefined
			}
		>
			{displayItems.map((item) => (
				<HorizontalMovieItem
					key={item.friendly_token || item.url}
					title={item.title}
					imageSrc={item.thumbnail_url}
					previewSrc={item.preview_url || ''}
					link={item.url}
					duration={getMediaDurationLabel(item)}
					subtitle={getAuthorName(item)}
					subtitleLink={getAuthorLink(item)}
					metadata={buildMetadata(item, hideViews)}
					{...getCategoryBadge(item)}
				/>
			))}

			{hasMoreItems ? <div ref={loadMoreRef} data-load-more aria-hidden="true" className="h-px w-full" /> : null}
		</div>
	);
}

RelatedMedia.propTypes = {
	// The film's column; the list scrolls and ends level with it while the two sit side by side.
	fillBeside: PropTypes.instanceOf(typeof Element === 'undefined' ? Object : Element),
	hideFirst: PropTypes.bool,
};

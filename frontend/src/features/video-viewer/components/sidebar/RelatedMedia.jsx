import React, { useCallback, useEffect, useRef, useState } from 'react';
import PropTypes from 'prop-types';

import PageStore from '../../../../static/js/pages/_PageStore';
import MediaPageStore from '../../../../static/js/pages/MediaPage/store.js';

import { HorizontalMovieItem } from '../../../shared/components/MovieItem/MovieItem';
import { getMediaDurationLabel } from '../../../home/utils/mediaList';
import { buildMetadata, getAuthorLink, getAuthorName, getCategoryBadge } from '../../utils/mediaCardMetadata';

// Beside the film, the list never shrinks below this many cards, however tall the
// comments above it grow.
const MIN_FILL_COUNT = 3;

// How many cards of `list` end above `bottom`, estimating the cards not rendered yet
// from the height of those that are.
function countCardsAbove(list, bottom) {
	const cards = Array.from(list.children).filter((child) => !child.hasAttribute('data-load-more'));
	if (!cards.length) {
		return 0;
	}

	let fits = 0;
	while (fits < cards.length && cards[fits].getBoundingClientRect().bottom <= bottom) {
		fits += 1;
	}

	if (fits < cards.length) {
		return fits;
	}

	const gap = parseFloat(window.getComputedStyle(list).rowGap) || 0;
	const lastBottom = cards[cards.length - 1].getBoundingClientRect().bottom;
	const step = (lastBottom - list.getBoundingClientRect().top + gap) / cards.length;

	return step > 0 ? fits + Math.max(0, Math.floor((bottom - lastBottom) / step)) : fits;
}

function readRelatedMedia() {
	const md = MediaPageStore.get('media-data');
	return md?.related_media?.length ? md.related_media : null;
}

/**
 * Related media under Up next. While the sidebar sits beside the film's column
 * (`fillBeside`), the list shows only the cards that end level with that column, so
 * the sidebar leaves no blank space under the film. Once the sidebar wraps below the
 * film, the list loads more as the page scrolls.
 */
export function RelatedMedia({ fillBeside = null, hideFirst = true }) {
	const [items, setItems] = useState(readRelatedMedia());
	const [mediaType, setMediaType] = useState(MediaPageStore.get('media-type'));
	const initialSize = PageStore.get('config-options').pages.media.related.initialSize;
	const [visibleCount, setVisibleCount] = useState(initialSize);
	const loadMoreRef = useRef(null);
	const listRef = useRef(null);
	// How many cards fit beside the film's column; null while the sidebar is below it.
	const [fillCount, setFillCount] = useState(null);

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
	const fillsBeside = fillCount !== null;
	const displayItems = relatedItems.slice(0, fillsBeside ? fillCount : visibleCount);
	const hasMoreItems = !fillsBeside && visibleCount < relatedItems.length;
	const hasItems = displayItems.length > 0;

	useEffect(() => {
		const list = listRef.current;

		if (!fillBeside || !list || typeof ResizeObserver === 'undefined') {
			setFillCount(null);
			return undefined;
		}

		let frame = 0;

		function measure() {
			const column = fillBeside.getBoundingClientRect();
			const listBox = list.getBoundingClientRect();
			const beside = listBox.left >= column.right - 1 || listBox.right <= column.left + 1;

			if (!beside) {
				setFillCount(null);
				return;
			}

			// The sidebar's own bottom padding stays inside the film column's height.
			const sidebarPadding = parseFloat(window.getComputedStyle(list.parentElement).paddingBottom) || 0;
			setFillCount(Math.max(MIN_FILL_COUNT, countCardsAbove(list, column.bottom - sidebarPadding)));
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

		if (typeof IntersectionObserver === 'undefined') {
			function onScroll() {
				if (loadMoreElement.getBoundingClientRect().top <= window.innerHeight) {
					loadNextPage();
				}
			}

			window.addEventListener('scroll', onScroll, { passive: true });
			window.addEventListener('resize', onScroll);
			onScroll();

			return () => {
				window.removeEventListener('scroll', onScroll);
				window.removeEventListener('resize', onScroll);
			};
		}

		const observer = new IntersectionObserver((entries) => {
			if (entries.some((entry) => entry.isIntersecting)) {
				loadNextPage();
			}
		});

		observer.observe(loadMoreElement);

		return () => observer.disconnect();
	}, [hasMoreItems, loadNextPage, visibleCount]);

	if (!displayItems.length) return null;

	return (
		<div ref={listRef} className="flex flex-col gap-size-20 mt-6 items-start">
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
	// The film's column; the list ends level with it while the two sit side by side.
	fillBeside: PropTypes.instanceOf(typeof Element === 'undefined' ? Object : Element),
	hideFirst: PropTypes.bool,
};

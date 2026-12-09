import { cn } from '../../shared/utils/classNames';

const PAGE_BUTTON =
	'body-body-14-medium h-9 min-w-9 cursor-pointer rounded-ds-4 border border-border bg-bg-surface-raised px-2 text-text disabled:cursor-not-allowed disabled:opacity-45 max-sm:h-11 max-sm:min-w-11';

// At most five page numbers, centred on the current page.
function pageWindow(page, totalPages) {
	const start = Math.max(1, Math.min(page - 2, totalPages - 4));
	const end = Math.min(totalPages, start + 4);
	return Array.from({ length: end - start + 1 }, (_, index) => start + index);
}

/** "Showing X of Y" and the page buttons under a manage table; page 1 shows even when it is the only page. */
export function ManagePagination({ shown, total, noun = 'entries', page, totalPages, onPageChange }) {
	const pageCount = Math.max(1, totalPages);
	return (
		<div className="flex flex-wrap items-center justify-between gap-3 border-t border-border-subtle px-4 py-3">
			<span className="body-body-14-regular text-text-muted">
				Showing {shown} of {total} {noun}
			</span>
			<nav aria-label="Pages" className="flex max-w-full flex-wrap items-center gap-1">
				<button
					type="button"
					className={PAGE_BUTTON}
					aria-label="Previous page"
					disabled={page <= 1}
					onClick={() => onPageChange(page - 1)}
				>
					‹
				</button>
				{pageWindow(page, pageCount).map((number) => (
					<button
						key={number}
						type="button"
						aria-current={number === page ? 'page' : undefined}
						aria-label={`Page ${number}`}
						className={cn(
							PAGE_BUTTON,
							number === page && 'border-bg-primary bg-bg-primary text-text-on-primary'
						)}
						onClick={() => onPageChange(number)}
					>
						{number}
					</button>
				))}
				<button
					type="button"
					className={PAGE_BUTTON}
					aria-label="Next page"
					disabled={page >= pageCount}
					onClick={() => onPageChange(page + 1)}
				>
					›
				</button>
			</nav>
		</div>
	);
}

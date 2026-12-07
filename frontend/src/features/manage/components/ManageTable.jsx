import { cn } from '../../shared/utils/classNames';

/**
 * The manage data table. On a phone each row becomes a card, and a cell with
 * `mobileLabel` shows its column name beside the value. The ARIA table roles
 * keep the table semantics while CSS changes the display.
 *
 * Columns: {key, label, render(row), align?, mobileLabel?, className?}.
 */
export function ManageTable({ caption, columns, rows, rowKey, isRowSelected = () => false }) {
	return (
		<div className="overflow-x-auto">
			<div
				role="table"
				aria-label={caption}
				className="table w-full min-w-[660px] border-collapse max-sm:block max-sm:min-w-0"
			>
				<div role="rowgroup" className="table-header-group max-sm:sr-only">
					<div role="row" className="table-row">
						{columns.map((column) => (
							<div
								key={column.key}
								role="columnheader"
								className={cn(
									'body-body-12-bold table-cell whitespace-nowrap border-b border-border bg-bg-surface-muted p-3 text-text-muted',
									column.align === 'right' ? 'text-right' : 'text-left'
								)}
							>
								{column.label}
							</div>
						))}
					</div>
				</div>
				<div role="rowgroup" className="table-row-group max-sm:block">
					{rows.map((row) => (
						<div
							key={rowKey(row)}
							role="row"
							className={cn(
								'table-row max-sm:flex max-sm:flex-col max-sm:gap-1 max-sm:border-b max-sm:border-border-subtle max-sm:px-4 max-sm:py-3',
								isRowSelected(row) ? 'bg-bg-surface-highlight' : 'hover:bg-bg-surface-hover'
							)}
						>
							{columns.map((column) => (
								<div
									key={column.key}
									role="cell"
									data-label={column.mobileLabel ? column.label : undefined}
									className={cn(
										'body-body-14-regular table-cell border-b border-border-subtle p-3 align-middle',
										'max-sm:flex max-sm:min-w-0 max-sm:items-center max-sm:justify-between max-sm:gap-3 max-sm:border-0 max-sm:p-0',
										column.mobileLabel &&
											'max-sm:before:text-xs max-sm:before:font-medium max-sm:before:text-text-muted max-sm:before:content-[attr(data-label)]',
										column.align === 'right' ? 'text-right' : 'text-left',
										column.className
									)}
								>
									{column.render(row)}
								</div>
							))}
						</div>
					))}
				</div>
			</div>
		</div>
	);
}

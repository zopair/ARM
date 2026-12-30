def table_from_html(html):
    return [[cell.strip() for cell in row] for row in html]

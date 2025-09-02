from crawler import extract_document_links


def test_extract_document_links_basic():
	html = """
	<html><body>
		<a href="/files/a.pdf">A</a>
		<a href="https://example.com/b.docx">B</a>
		<a href="/files/c.txt">C</a>
	</body></html>
	"""
	base = "https://example.org/page.html"
	links = extract_document_links(html, base)
	assert links == [
		"https://example.org/files/a.pdf",
		"https://example.com/b.docx",
	]


import unittest
from card_details import CardText


class CardTextTests(unittest.TestCase):
    def test_visible_quantity_and_article_no_script_execution(self):
        parser=CardText()
        parser.feed('<h1>EEP диски</h1><div>Артикул производителя</div><div>15A130004</div>'
                    '<div>Количество в комплекте</div><div>2</div>'
                    '<script>throw new Error("never execute");</script><style>body{}</style>')
        text=parser.result()
        self.assertIn('15A130004',text);self.assertIn('комплекте\n2',text)
        self.assertNotIn('throw',text);self.assertNotIn('body{}',text)

    def test_structured_product_data_excludes_seller_prices(self):
        parser=CardText()
        parser.feed('<script type="application/ld+json">{"@type":"Product","sku":"x","brand":{"name":"EEP"},'
                    '"additionalProperty":[{"name":"Количество","value":2}],"offers":{"price":999}}</script>')
        text=parser.result()
        self.assertIn('EEP',text);self.assertIn('Количество',text)
        self.assertNotIn('999',text)

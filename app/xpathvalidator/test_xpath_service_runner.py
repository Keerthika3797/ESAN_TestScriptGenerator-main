from app.xpathvalidator.xpath_service import XPathService


ARTIFACTS_BASE = "recordings"
TEST_NAME = "Create-Invioce-trail1"


def main():
    service = XPathService(ARTIFACTS_BASE)
    result = service.process_steps_file(TEST_NAME)
    print(result)


if __name__ == "__main__":
    main()
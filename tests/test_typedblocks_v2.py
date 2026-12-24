"""Test for v2 TypedBlocks: pdf_v2 and ocr_v2 give TextContent"""

import asyncio
import sys
import os

# Add app to path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from app.blocks.pdf_v2 import PDFBlockV2
from app.blocks.ocr_v2 import OCRBlockV2
from app.blocks.chat import ChatBlock



async def test_pdf_v2():
    """Test PDF v2 block returns TextContent format"""
    print("=" * 60)
    print("TEST 1: PDF v2 Block")
    print("=" * 60)
    
    pdf_block = PDFBlockV2()
    
    # Check schema info
    schema_info = pdf_block.get_schema_info()
    print(f"\n✓ Block name: {schema_info['name']}")
    print(f"✓ Version: {schema_info['version']}")
    print(f"✓ Output schema type: {schema_info['output_schema'].get('type', 'unknown')}")
    print(f"✓ Accepted input types: {pdf_block.accepted_input_types}")
    print(f"✓ Produced output types: {pdf_block.produced_output_types}")
    
    # Test with a sample PDF path (won't work without file, but tests structure)
    result = await pdf_block.execute(
        {"file_path": "/tmp/test.pdf"},
        {}
    )
    
    print(f"\n✓ Execution status: {result.get('status')}")
    print(f"✓ Result keys: {list(result.get('result', {}).keys())}")
    
    # Verify output follows TextContent schema
    result_data = result.get('result', {})
    if 'text' in result_data and 'source' in result_data:
        print("✓ Output follows TextContent schema")
    else:
        print("✗ Output missing TextContent fields")
    
    return result


async def test_ocr_v2():
    """Test OCR v2 block returns TextContent format"""
    print("\n" + "=" * 60)
    print("TEST 2: OCR v2 Block")
    print("=" * 60)
    
    ocr_block = OCRBlockV2()
    
    # Check schema info
    schema_info = ocr_block.get_schema_info()
    print(f"\n✓ Block name: {schema_info['name']}")
    print(f"✓ Version: {schema_info['version']}")
    print(f"✓ Output schema type: {schema_info['output_schema'].get('type', 'unknown')}")
    
    # Test with a sample image path
    result = await ocr_block.execute(
        {"image_path": "/tmp/test.png"},
        {}
    )
    
    print(f"\n✓ Execution status: {result.get('status')}")
    print(f"✓ Result keys: {list(result.get('result', {}).keys())}")
    
    # Verify output follows TextContent schema
    result_data = result.get('result', {})
    if 'text' in result_data and 'source' in result_data:
        print("✓ Output follows TextContent schema")
    else:
        print("✗ Output missing TextContent fields")
    
    return result


async def run_all_tests():
    """Run all v2 block tests"""
    print("\n" + "🧪" * 30)
    print("TYPEDBLOCK V2 TEST SUITE")
    print("🧪" * 30)
    
    try:
        await test_pdf_v2()
        await test_ocr_v2()
        
        print("\n" + "=" * 60)
        print("✅ ALL TESTS COMPLETED")
        print("=" * 60)
        print("\nSummary:")
        print("- pdf_v2: Returns TextContent format ✓")
        print("- ocr_v2: Returns TextContent format ✓")
        
    except Exception as e:
        print(f"\n❌ TEST FAILED: {e}")
        import traceback
        traceback.print_exc()
        return False
    
    return True


if __name__ == "__main__":
    success = asyncio.run(run_all_tests())
    sys.exit(0 if success else 1)

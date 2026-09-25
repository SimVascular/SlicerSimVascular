/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#include "vtkSlicerEllipseRepresentation2D.h"

#include "vtkMRMLMarkupsEllipseNode.h"

// VTK includes
#include <vtkActor2D.h>
#include <vtkCellArray.h>
#include <vtkLineSource.h>
#include <vtkMath.h>
#include <vtkNew.h>
#include <vtkPlane.h>
#include <vtkPoints.h>
#include <vtkPolyData.h>
#include <vtkPolyDataMapper2D.h>
#include <vtkTextActor.h>
#include <vtkTransformPolyDataFilter.h>

#include <cmath>

namespace
{
// Normals from GetNormalWorld() should match near-exactly when the reslice view is
// driven by the same SetSliceToRASByNTP() call used to place the contour, so these
// only need to tolerate floating-point noise, not genuine ambiguity.
constexpr double NormalAlignmentTolerance = 0.999; // 
constexpr double DistanceToleranceMm = 0.001;
}

//------------------------------------------------------------------------------
vtkStandardNewMacro(vtkSlicerEllipseRepresentation2D);

//------------------------------------------------------------------------------
vtkSlicerEllipseRepresentation2D::vtkSlicerEllipseRepresentation2D()
{
  this->EllipseWorldPoints = vtkSmartPointer<vtkPoints>::New();
  this->EllipseWorldPoints->SetNumberOfPoints(vtkSlicerEllipseRepresentation2D::EllipseResolution);

  vtkNew<vtkCellArray> lines;
  lines->InsertNextCell(vtkSlicerEllipseRepresentation2D::EllipseResolution + 1);
  for (int i = 0; i < vtkSlicerEllipseRepresentation2D::EllipseResolution; ++i)
  {
    lines->InsertCellPoint(i);
  }
  lines->InsertCellPoint(0); // close the loop

  this->EllipsePolyData = vtkSmartPointer<vtkPolyData>::New();
  this->EllipsePolyData->SetPoints(this->EllipseWorldPoints);
  this->EllipsePolyData->SetLines(lines);

  this->EllipseWorldToSliceTransformer = vtkSmartPointer<vtkTransformPolyDataFilter>::New();
  this->EllipseWorldToSliceTransformer->SetTransform(this->WorldToSliceTransform);
  this->EllipseWorldToSliceTransformer->SetInputData(this->EllipsePolyData);

  this->EllipseMapper = vtkSmartPointer<vtkPolyDataMapper2D>::New();
  this->EllipseMapper->SetInputConnection(this->EllipseWorldToSliceTransformer->GetOutputPort());

  this->EllipseActor = vtkSmartPointer<vtkActor2D>::New();
  this->EllipseActor->SetMapper(this->EllipseMapper);

  this->Axis1Source = vtkSmartPointer<vtkLineSource>::New();
  this->Axis1WorldToSliceTransformer = vtkSmartPointer<vtkTransformPolyDataFilter>::New();
  this->Axis1WorldToSliceTransformer->SetTransform(this->WorldToSliceTransform);
  this->Axis1WorldToSliceTransformer->SetInputConnection(this->Axis1Source->GetOutputPort());
  this->Axis1Mapper = vtkSmartPointer<vtkPolyDataMapper2D>::New();
  this->Axis1Mapper->SetInputConnection(this->Axis1WorldToSliceTransformer->GetOutputPort());
  this->Axis1Actor = vtkSmartPointer<vtkActor2D>::New();
  this->Axis1Actor->SetMapper(this->Axis1Mapper);

  this->Axis2Source = vtkSmartPointer<vtkLineSource>::New();
  this->Axis2WorldToSliceTransformer = vtkSmartPointer<vtkTransformPolyDataFilter>::New();
  this->Axis2WorldToSliceTransformer->SetTransform(this->WorldToSliceTransform);
  this->Axis2WorldToSliceTransformer->SetInputConnection(this->Axis2Source->GetOutputPort());
  this->Axis2Mapper = vtkSmartPointer<vtkPolyDataMapper2D>::New();
  this->Axis2Mapper->SetInputConnection(this->Axis2WorldToSliceTransformer->GetOutputPort());
  this->Axis2Actor = vtkSmartPointer<vtkActor2D>::New();
  this->Axis2Actor->SetMapper(this->Axis2Mapper);
}

//------------------------------------------------------------------------------
vtkSlicerEllipseRepresentation2D::~vtkSlicerEllipseRepresentation2D() = default;

//------------------------------------------------------------------------------
void vtkSlicerEllipseRepresentation2D::PrintSelf(ostream& os, vtkIndent indent)
{
  Superclass::PrintSelf(os, indent);
}

//----------------------------------------------------------------------
void vtkSlicerEllipseRepresentation2D::GetActors(vtkPropCollection* pc)
{
  this->EllipseActor->GetActors(pc);
  this->Axis1Actor->GetActors(pc);
  this->Axis2Actor->GetActors(pc);
  this->Superclass::GetActors(pc);
}

//----------------------------------------------------------------------
void vtkSlicerEllipseRepresentation2D::ReleaseGraphicsResources(vtkWindow* win)
{
  this->EllipseActor->ReleaseGraphicsResources(win);
  this->Axis1Actor->ReleaseGraphicsResources(win);
  this->Axis2Actor->ReleaseGraphicsResources(win);
  this->Superclass::ReleaseGraphicsResources(win);
}

//----------------------------------------------------------------------
int vtkSlicerEllipseRepresentation2D::RenderOverlay(vtkViewport* viewport)
{
  int count = 0;
  if (this->EllipseActor->GetVisibility())
  {
    count += this->EllipseActor->RenderOverlay(viewport);
  }
  if (this->Axis1Actor->GetVisibility())
  {
    count += this->Axis1Actor->RenderOverlay(viewport);
  }
  if (this->Axis2Actor->GetVisibility())
  {
    count += this->Axis2Actor->RenderOverlay(viewport);
  }
  count += this->Superclass::RenderOverlay(viewport);
  return count;
}

//-----------------------------------------------------------------------------
int vtkSlicerEllipseRepresentation2D::RenderOpaqueGeometry(vtkViewport* viewport)
{
  int count = 0;
  if (this->EllipseActor->GetVisibility())
  {
    count += this->EllipseActor->RenderOpaqueGeometry(viewport);
  }
  if (this->Axis1Actor->GetVisibility())
  {
    count += this->Axis1Actor->RenderOpaqueGeometry(viewport);
  }
  if (this->Axis2Actor->GetVisibility())
  {
    count += this->Axis2Actor->RenderOpaqueGeometry(viewport);
  }
  count += this->Superclass::RenderOpaqueGeometry(viewport);
  return count;
}

//-----------------------------------------------------------------------------
int vtkSlicerEllipseRepresentation2D::RenderTranslucentPolygonalGeometry(vtkViewport* viewport)
{
  int count = 0;
  if (this->EllipseActor->GetVisibility())
  {
    count += this->EllipseActor->RenderTranslucentPolygonalGeometry(viewport);
  }
  if (this->Axis1Actor->GetVisibility())
  {
    count += this->Axis1Actor->RenderTranslucentPolygonalGeometry(viewport);
  }
  if (this->Axis2Actor->GetVisibility())
  {
    count += this->Axis2Actor->RenderTranslucentPolygonalGeometry(viewport);
  }
  count += this->Superclass::RenderTranslucentPolygonalGeometry(viewport);
  return count;
}

//-----------------------------------------------------------------------------
vtkTypeBool vtkSlicerEllipseRepresentation2D::HasTranslucentPolygonalGeometry()
{
  if (this->Superclass::HasTranslucentPolygonalGeometry())
  {
    return true;
  }
  if (this->EllipseActor->GetVisibility() && this->EllipseActor->HasTranslucentPolygonalGeometry())
  {
    return true;
  }
  if (this->Axis1Actor->GetVisibility() && this->Axis1Actor->HasTranslucentPolygonalGeometry())
  {
    return true;
  }
  if (this->Axis2Actor->GetVisibility() && this->Axis2Actor->HasTranslucentPolygonalGeometry())
  {
    return true;
  }
  return false;
}

// -----------------------------------------------------------------------------
void vtkSlicerEllipseRepresentation2D::UpdateFromMRML(vtkMRMLNode* caller, unsigned long event, void* callData /*=nullptr*/)
{
  Superclass::UpdateFromMRML(caller, event, callData);

  this->NeedToRenderOn();

  vtkMRMLMarkupsEllipseNode* ellipseNode = vtkMRMLMarkupsEllipseNode::SafeDownCast(this->GetMarkupsNode());
  if (!ellipseNode || //
      ellipseNode->GetNumberOfDefinedControlPoints(true) != ellipseNode->GetRequiredNumberOfControlPoints() || //
      !this->IsDisplayable())
  {
    this->EllipseActor->SetVisibility(false);
    this->Axis1Actor->SetVisibility(false);
    this->Axis2Actor->SetVisibility(false);
    this->TextActor->SetVisibility(false);
    return;
  }

  this->BuildEllipseGeometry();

  // Only show the full ellipse when the current slice plane coincides with the
  // ellipse's own plane (matching normal, ~zero offset) - matching normal alignment
  // alone would still pass for any slice whose crossing-line with the ellipse's plane
  // happens to pass within the ellipse's extent, which is a whole band of slices, not
  // just the ellipse's own plane.
  double sliceNormal[3] = { 0.0 };
  this->SlicePlane->GetNormal(sliceNormal);
  vtkMath::Normalize(sliceNormal);

  double ellipseNormal[3] = { 0.0 };
  ellipseNode->GetNormalWorld(ellipseNormal);
  double center[3] = { 0.0 };
  ellipseNode->GetCenterWorld(center);

  double alignment = std::abs(vtkMath::Dot(sliceNormal, ellipseNormal));
  double distance = std::abs(this->SlicePlane->DistanceToPlane(center));

  if (alignment < NormalAlignmentTolerance || distance > DistanceToleranceMm)
  {
    // The current slice isn't the ellipse's own plane - hide it, matching how
    // curve-based contours (Polygon/SplinePolygon) already only show near their plane.
    this->EllipseActor->SetVisibility(false);
    this->Axis1Actor->SetVisibility(false);
    this->Axis2Actor->SetVisibility(false);
    this->TextActor->SetVisibility(false);
    return;
  }

  this->EllipseActor->SetVisibility(true);
  this->EllipseActor->SetProperty(this->GetControlPointsPipeline(Unselected)->Property);

  this->Axis1Actor->SetVisibility(true);
  this->Axis1Actor->SetProperty(this->GetControlPointsPipeline(Unselected)->Property);

  this->Axis2Actor->SetVisibility(true);
  this->Axis2Actor->SetProperty(this->GetControlPointsPipeline(Unselected)->Property);

  double axis1PointDisplayPosition[3] = { 0.0 };
  this->GetNthControlPointDisplayPosition(1, axis1PointDisplayPosition);
  this->TextActor->SetDisplayPosition(static_cast<int>(axis1PointDisplayPosition[0]), static_cast<int>(axis1PointDisplayPosition[1]));
  this->TextActor->SetVisibility(this->MarkupsDisplayNode->GetPropertiesLabelVisibility());
}

//------------------------------------------------------------------------------
void vtkSlicerEllipseRepresentation2D::BuildEllipseGeometry()
{
  vtkMRMLMarkupsEllipseNode* ellipseNode = vtkMRMLMarkupsEllipseNode::SafeDownCast(this->GetMarkupsNode());
  if (!ellipseNode)
  {
    return;
  }

  double center[3] = { 0.0 };
  ellipseNode->GetCenterWorld(center);

  double v1[3] = { 0.0 };
  double v2[3] = { 0.0 };
  ellipseNode->GetAxis1VectorWorld(v1);
  ellipseNode->GetAxis2VectorWorld(v2);

  for (int i = 0; i < vtkSlicerEllipseRepresentation2D::EllipseResolution; ++i)
  {
    double theta = 2.0 * vtkMath::Pi() * i / vtkSlicerEllipseRepresentation2D::EllipseResolution;
    double cosTheta = cos(theta);
    double sinTheta = sin(theta);
    double point[3];
    for (int c = 0; c < 3; ++c)
    {
      point[c] = center[c] + v1[c] * cosTheta + v2[c] * sinTheta;
    }
    this->EllipseWorldPoints->SetPoint(i, point);
  }
  this->EllipsePolyData->Modified();

  double p1[3] = { center[0] + v1[0], center[1] + v1[1], center[2] + v1[2] };
  double p2[3] = { center[0] + v2[0], center[1] + v2[1], center[2] + v2[2] };
  this->Axis1Source->SetPoint1(center);
  this->Axis1Source->SetPoint2(p1);
  this->Axis2Source->SetPoint1(center);
  this->Axis2Source->SetPoint2(p2);
}
